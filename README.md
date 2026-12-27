# RSS summary publisher

Validates public FL.ru and Workspace feeds and deploys compact XML summaries to a configured HTTPS receiver. No feed data is stored in this repository. Configure PUBLISH_URL and PUBLISH_KEY as Actions secrets. Run locally with DRY_RUN=1 python3 publish.py to validate without publishing.
