# HTS조회상위20종목

- **API ID**: `국내주식-214`

- **API 통신방식**: `REST`
- **메뉴 위치**: `[국내주식] 순위분석`
- **HTTP Method**: `GET`
- **URL 명**: `/uapi/domestic-stock/v1/ranking/hts-top-view`
- **실전 TR_ID**: `HHMCM000100C0`
- **모의 TR_ID**: `모의투자 미지원`
- **실전 Domain**: `https://openapi.koreainvestment.com:9443`
- **모의 Domain**: `모의투자 미지원`

## 개요

HTS조회상위20종목 API입니다. 
한국투자 HTS(eFriend Plus) &gt; [0158] 조회종목상위 화면의 "종목명", "종목코드" 표시 기능을 API로 개발한 사항으로, 해당 화면을 참고하시면 기능을 이해하기 쉽습니다.

## Request Header

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |
| content-type | 컨텐츠타입 | string | Y | 40 | application/json; charset=utf-8 |
| authorization | 접근토큰 | string | Y | 350 | OAuth 토큰이 필요한 API 경우 발급한 Access token  일반고객(Access token 유효기간 1일, OAuth 2.0의 Client Credentials Grant 절차를 준용)  법인(Access token 유효기간 3개월, Refresh token 유효기간 1년, OAuth 2.0의 Authorization Code Grant 절차 |
| appkey | 앱키 | string | Y | 36 | 한국투자증권 홈페이지에서 발급받은 appkey (절대 노출되지 않도록 주의해주세요.) |
| appsecret | 앱시크릿키 | string | Y | 180 | 한국투자증권 홈페이지에서 발급받은 appkey (절대 노출되지 않도록 주의해주세요.) |
| personalseckey | 고객식별키 | string | N | 180 | [법인 필수] 제휴사 회원 관리를 위한 고객식별키 |
| tr_id | 거래ID | string | Y | 13 | HHMCM000100C0 |
| tr_cont | 연속 거래 여부 | string | N | 1 | tr_cont를 이용한 다음조회 불가 API |
| custtype | 고객 타입 | string | Y | 1 | B : 법인  P : 개인 |
| seq_no | 일련번호 | string | N | 2 | [법인 필수] 001 |
| mac_address | 맥주소 | string | N | 12 | 법인고객 혹은 개인고객의 Mac address 값 |
| phone_number | 핸드폰번호 | string | N | 12 | [법인 필수] 제휴사APP을 사용하는 경우 사용자(회원) 핸드폰번호  ex) 01011112222 (하이픈 등 구분값 제거) |
| ip_addr | 접속 단말 공인 IP | string | N | 12 | [법인 필수] 사용자(회원)의 IP Address |
| gt_uid | Global UID | string | N | 32 | [법인 전용] 거래고유번호로 사용하므로 거래별로 UNIQUE해야 함 |

## Request Query Parameter

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |

## Response Header

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |
| content-type | 컨텐츠타입 | string | Y | 40 | application/json; charset=utf-8 |
| tr_id | 거래ID | string | Y | 13 | 요청한 tr_id |
| tr_cont | 연속 거래 여부 | string | N | 1 | tr_cont를 이용한 다음조회 불가 API |
| gt_uid | Global UID | string | N | 32 | [법인 전용] 거래고유번호로 사용하므로 거래별로 UNIQUE해야 함 |

## Response Body

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |
| rt_cd | 성공 실패 여부 | string | Y | 1 |  |
| msg_cd | 응답코드 | string | Y | 8 |  |
| msg1 | 응답메세지 | string | Y | 80 |  |
| output1 | 응답상세 | object | Y |  |  |
| mrkt_div_cls_code | 시장구분 | string | Y | 9 | J : 코스피, Q : 코스닥 |
| mksc_shrn_iscd | 종목코드 | string | Y | 2 | 종목코드 |
| 없음 |  |  |  |  |  |
| {
    "output1": [
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "005930"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "233740"
        },
        {
            "mrkt_div_cls_code": "Q",
            "mksc_shrn_iscd": "458650"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "042660"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "251340"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "000660"
        },
        {
            "mrkt_div_cls_code": "Q",
            "mksc_shrn_iscd": "196170"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "475560"
        },
        {
            "mrkt_div_cls_code": "Q",
            "mksc_shrn_iscd": "163280"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "001470"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "272210"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "017860"
        },
        {
            "mrkt_div_cls_code": "Q",
            "mksc_shrn_iscd": "475960"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "000100"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "035420"
        },
        {
            "mrkt_div_cls_code": "Q",
            "mksc_shrn_iscd": "460930"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "066970"
        },
        {
            "mrkt_div_cls_code": "Q",
            "mksc_shrn_iscd": "378800"
        },
        {
            "mrkt_div_cls_code": "J",
            "mksc_shrn_iscd": "373220"
        },
        {
            "mrkt_div_cls_code": "Q",
            "mksc_shrn_iscd": "255220"
        }
    ],
    "rt_cd": "0",
    "msg_cd": "MCA00000",
    "msg1": "정상처리 되었습니다."
} |  |  |  |  |  |

> 원본 시트명: `HTS조회상위20종목`
