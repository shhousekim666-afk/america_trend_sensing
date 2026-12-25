"""재시도 포함 GET — 일시적 네트워크 오류·429·5xx 로 수집 전체가 실패하지 않게 한다."""

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def get(url: str, **kwargs) -> requests.Response:
    """최대 3회 재시도(점증 대기). 최종 실패와 4xx 는 예외."""
    retry = Retry(total=3, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=("GET",), raise_on_status=False)
    with requests.Session() as s:
        s.mount("https://", HTTPAdapter(max_retries=retry))
        r = s.get(url, **kwargs)
    r.raise_for_status()
    return r
