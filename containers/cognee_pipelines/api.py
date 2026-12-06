import requests


class Api:
    def __init__(self, url, headers):
        self.url = url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update(headers)

    def request(self, method, endpoint, timeout=30, missing_ok=False, **kwargs):
        response = self.session.request(
            method, f"{self.url}/{endpoint}", timeout=(10, timeout), allow_redirects=False, **kwargs
        )
        if missing_ok and response.status_code == 404:
            response.close()
            return None
        if not 200 <= response.status_code < 300:
            response.close()
            raise ValueError(f"{method} {endpoint} returned HTTP {response.status_code}")
        return response

    def json(self, method, endpoint, **kwargs):
        response = self.request(method, endpoint, **kwargs)
        if response is None:
            return None
        with response:
            return response.json() if response.content else None
