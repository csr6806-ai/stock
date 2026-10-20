from utils import http_gate

CONTENT_TYPE = "application/json;charset=UTF-8"


def post_api(
    host: str,
    endpoint: str,
    *,
    api_id: str | None = None,
    token: str | None = None,
    body: dict | None = None,
    cont_yn: str = "N",
    next_key: str = "",
    timeout: int = 10,
) -> tuple[dict, dict[str, str]]:
    """키움 REST API POST 호출. (응답 body, 응답 header 일부) 반환."""
    url = host + endpoint
    headers: dict[str, str] = {"Content-Type": CONTENT_TYPE}

    if api_id:
        headers["api-id"] = api_id
    if token:
        headers["authorization"] = f"Bearer {token}"
    if cont_yn:
        headers["cont-yn"] = cont_yn
    if next_key:
        headers["next-key"] = next_key

    # 429(호출 한도 초과) 재시도는 http_gate 가 키움 요청 전체를 잠시 멈추고 처리한다.
    response = http_gate.post(url, headers=headers, json=body or {}, timeout=timeout)
    response.raise_for_status()

    resp_headers = {
        "cont-yn": response.headers.get("cont-yn", "N"),
        "next-key": response.headers.get("next-key", ""),
        "api-id": response.headers.get("api-id", ""),
    }
    return response.json(), resp_headers


def collect_paged_results(
    host: str,
    endpoint: str,
    *,
    api_id: str,
    token: str,
    body: dict | None = None,
    timeout: int = 10,
) -> list[dict]:
    """cont-yn='Y'인 경우 next-key로 연속 조회하여 모든 페이지 body를 수집한다."""
    results: list[dict] = []
    cont_yn = "N"
    next_key = ""

    while True:
        page_body, page_headers = post_api(
            host,
            endpoint,
            api_id=api_id,
            token=token,
            body=body,
            cont_yn=cont_yn,
            next_key=next_key,
            timeout=timeout,
        )
        results.append(page_body)

        if page_headers.get("cont-yn") != "Y":
            break

        cont_yn = "Y"
        next_key = page_headers.get("next-key", "")

    return results
