from utils.settings import set_max_holdings


def handle_mxhold(count_raw: str) -> str:
    result = set_max_holdings(count_raw)
    if result is None:
        return (
            "개수는 0 이상의 정수로 입력해 주세요.\n"
            "예: mxhold 5 (최대 5종목), mxhold 0 (제한 없음)"
        )
    if result <= 0:
        return "보유 종목 수 제한을 해제했습니다. (mxhold 0)"
    return f"서로 다른 보유 종목을 최대 {result}개까지 허용하도록 설정했습니다."
