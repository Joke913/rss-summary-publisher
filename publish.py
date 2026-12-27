"""Validate two public RSS feeds and publish a minimal XML summary."""
import concurrent.futures
import html
import time
import email.utils
import json
import os
import re
import subprocess
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET

SOURCES = {
    'f': 'https://www.fl.ru/rss/projects.xml',
    'w': 'https://workspace.ru/tenders/rss/',
}

def summary(feed, raw):
    root = ET.Element('channel')
    for source in ET.fromstring(raw).findall('channel/item')[:95]:
        link = source.findtext('link', '')
        prefix = 'https://www.fl.ru/projects/' if feed == 'f' else 'https://workspace.ru/tenders/'
        if not link.startswith(prefix) or not source.findtext('pubDate'):
            continue
        item = ET.SubElement(root, 'item')
        for field in ('title', 'link', 'category', 'pubDate'):
            val = html.unescape(source.findtext(field, ''))
            if field == 'title':
                val = re.sub(r'\S+@\S+|(?:\+7|8)[\d ()-]{10,}|@[\w_]{4,}', '…', val)
            ET.SubElement(item, field).text = val[:500]
        if feed == 'f':
            # Only send known topic labels, never raw descriptions or contacts.
            desc = re.sub('<[^>]+>', ' ', html.unescape(source.findtext('description', '')))
            terms = ('Telegram', 'Mini App', 'Python', 'JavaScript', 'React', 'PHP',
                     'WordPress', 'Tilda', 'Битрикс', 'Figma', 'HTML', 'CSS',
                     'API', 'CRM', 'n8n', 'SEO', 'лендинг', 'бот', 'парсинг',
                     'интернет-магазин', 'интеграция', 'автоматизация')
            tags = [term for term in terms if re.search(r'\b' + re.escape(term) + r'\b', desc, re.I)]
            if tags:
                ET.SubElement(item, 'description').text = 'В описании · ' + ' · '.join(tags[:6])
        if feed == 'w':
            desc = re.sub('<[^>]+>', ' ', source.findtext('description', ''))
            price = re.search(r'Бюджет\s*:\s*([\d\sа-яА-Я₽.–-]{1,55}?руб)', desc)
            if price:
                ET.SubElement(item, 'description').text = price[0]
    if not len(root):
        raise ValueError('No valid records')
    return ET.tostring(root, encoding='unicode')

def post(payload):
    url = os.environ['PUBLISH_URL']
    if not url.startswith('https://') or not url.endswith('/rss'):
        raise ValueError('Invalid URL')
    data = json.dumps(payload, ensure_ascii=False).encode()
    header = 'X-Feed-Key: ' + os.environ['PUBLISH_KEY']
    config = 'header = "' + header + '"\n'
    # Keep the credential out of process arguments and error logs.
    import tempfile
    with tempfile.TemporaryFile() as stream:
        stream.write(data)
        stream.seek(0)
        fd = stream.fileno()
        response = subprocess.run(
            ['curl', '-fsS', '--connect-timeout', '6', '--max-time', '16', '--retry', '1', '--retry-connrefused',
             '-K', '-', '-H', 'Content-Type: application/json',
             '--data-binary', '@/dev/fd/' + str(fd), url],
            input=config.encode(), stdout=subprocess.PIPE, pass_fds=(fd,), check=True)
    return json.loads(response.stdout)

def delay(exc):
    value = (getattr(exc, 'headers', None) or {}).get('Retry-After', '')
    try:
        seconds = int(value) if value.isdigit() else int(email.utils.parsedate_to_datetime(value).timestamp()-time.time()+1)
        return min(604800, max(0, seconds))
    except (TypeError, ValueError, OverflowError):
        return 0

def read_feed(request):
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.read(2000000)
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt or getattr(exc,'code',0) not in (0,408,500,502,503,504) or delay(exc):
                raise
            time.sleep(2)

def publish(feed):
    stage = 'read'
    try:
        request = urllib.request.Request(SOURCES[feed], headers={'User-Agent':'RSS-Summary-Publisher/1.0', 'Accept':'application/rss+xml, application/xml, text/xml'})
        observed = int(time.time()*1000)
        xml = summary(feed, read_feed(request))
        if os.environ.get('DRY_RUN'):
            print(feed, len(ET.fromstring(xml)), 'valid')
            return True
        print(feed, 'validated', len(ET.fromstring(xml)))
        stage = 'publish'
        result = post(dict(feed=feed, xml=xml, observedAt=observed, trigger=os.getenv('TRIGGER','manual')))
        if result.get('ignored'):
            print(feed, 'obsolete snapshot skipped')
            return None
        if result.get('error') or not result.get('n'):
            raise ValueError('Ingestion failed')
        print(feed, result['n'], 'published')
        return True
    except Exception as exc:
        # A remote feed can be unavailable while the publisher remains healthy.
        # Do not send empty snapshots. The receiver tracks age per feed.
        if stage == 'read' and isinstance(exc, (urllib.error.URLError, TimeoutError)):
            status = getattr(exc, 'code', 0)
            if status in (403, 408, 429) or status >= 500 or not status:
                if not os.getenv('DRY_RUN'):
                    try:
                        post(dict(feed=feed, failure=status or 0, waitSeconds=delay(exc), observedAt=observed))
                    except Exception as error:
                        print(feed, 'status unavailable',type(error).__name__)
                        return False
                warning = f'{feed}: upstream unavailable ({status or "network"}), no data published'
                print('::warning::' + warning)
                if os.getenv('GITHUB_STEP_SUMMARY'):
                    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as log:
                        log.write(warning + '\n')
                return None
        print(feed, stage, type(exc).__name__, getattr(exc, 'code', ''))
        return False

if __name__ == '__main__':
    feeds = SOURCES
    if not os.getenv('DRY_RUN'):
        feeds = [key for key in post({'plan': True})['feeds'] if key in SOURCES]
        if not feeds:
            print('No feeds due')
            raise SystemExit(0)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        success = list(pool.map(publish, feeds))
    if not any(success) and all(x is None for x in success):
        print('::error::All upstream feeds unavailable')
    raise SystemExit(0 if any(success) and False not in success else 1)
