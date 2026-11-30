# ELW 투자지표추이(체결)

- **API ID**: `국내주식-172`

- **API 통신방식**: `REST`
- **메뉴 위치**: `[국내주식] ELW 시세`
- **HTTP Method**: `GET`
- **URL 명**: `/uapi/elw/v1/quotations/indicator-trend-ccnl`
- **실전 TR_ID**: `FHPEW02740100`
- **모의 TR_ID**: `모의투자 미지원`
- **실전 Domain**: `https://openapi.koreainvestment.com:9443`
- **모의 Domain**: `미지원`

## 개요

ELW 투자지표추이(체결) API입니다.
한국투자 HTS(eFriend Plus) &gt; [0274] ELW 투자지표추이 화면에서 "시간별 비교추이" 기능을 API로 개발한 사항으로, 해당 화면을 참고하시면 기능을 이해하기 쉽습니다.

## Request Header

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |
| content-type | 컨텐츠타입 | string | Y | 40 | application/json; charset=utf-8 |
| authorization | 접근토큰 | string | Y | 350 | OAuth 토큰이 필요한 API 경우 발급한 Access token  일반고객(Access token 유효기간 1일, OAuth 2.0의 Client Credentials Grant 절차를 준용)  법인(Access token 유효기간 3개월, Refresh token 유효기간 1년, OAuth 2.0의 Authorization Code Grant 절차 |
| appkey | 앱키 | string | Y | 36 | 한국투자증권 홈페이지에서 발급받은 appkey (절대 노출되지 않도록 주의해주세요.) |
| appsecret | 앱시크릿키 | string | Y | 180 | 한국투자증권 홈페이지에서 발급받은 appkey (절대 노출되지 않도록 주의해주세요.) |
| personalseckey | 고객식별키 | string | N | 180 | [법인 필수] 제휴사 회원 관리를 위한 고객식별키 |
| tr_id | 거래ID | string | Y | 13 | FHPEW02740100 |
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
| FID_COND_MRKT_DIV_CODE | 조건시장분류코드 | string | Y | 2 | 시장구분코드 (W) |
| FID_INPUT_ISCD | 입력종목코드 | string | Y | 12 | ex) 58J297(KBJ297삼성전자콜) |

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
| output | 응답상세 | object array | Y |  | array |
| stck_cntg_hour | 주식체결시간 | string | Y | 6 |  |
| elw_prpr | ELW현재가 | string | Y | 10 |  |
| prdy_vrss_sign | 전일대비부호 | string | Y | 1 |  |
| prdy_vrss | 전일대비 | string | Y | 10 |  |
| prdy_ctrt | 전일대비율 | string | Y | 82 |  |
| acml_vol | 누적거래량 | string | Y | 18 |  |
| lvrg_val | 레버리지값 | string | Y | 114 |  |
| gear | 기어링 | string | Y | 84 |  |
| tmvl_val | 시간가치값 | string | Y | 132 |  |
| invl_val | 내재가치값 | string | Y | 132 |  |
| prit | 패리티 | string | Y | 112 |  |
| apprch_rate | 접근도 | string | Y | 112 |  |
| FID_COND_MRKT_DIV_CODE:W
FID_INPUT_ISCD:57K281 |  |  |  |  |  |
| {
    "output": [
        {
            "stck_cntg_hour": "125151",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "827720",
            "lvrg_val": "-10.8818",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "113228",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "772020",
            "lvrg_val": "-10.7220",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "112254",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "762920",
            "lvrg_val": "-10.7587",
            "gear": "19.6000",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "112254",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "753820",
            "lvrg_val": "-10.7587",
            "gear": "19.6000",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "112028",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "707220",
            "lvrg_val": "-10.6040",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "112028",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "692220",
            "lvrg_val": "-10.6040",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "111947",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "651530",
            "lvrg_val": "-10.6040",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "105955",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "599740",
            "lvrg_val": "-10.7413",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "105955",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "559050",
            "lvrg_val": "-10.7413",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "100603",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "544050",
            "lvrg_val": "-10.6177",
            "gear": "19.6000",
            "tmvl_val": "24.00",
            "invl_val": "16.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "100541",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "544040",
            "lvrg_val": "-10.6177",
            "gear": "19.6000",
            "tmvl_val": "24.00",
            "invl_val": "16.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "100540",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "532200",
            "lvrg_val": "-10.6177",
            "gear": "19.6000",
            "tmvl_val": "24.00",
            "invl_val": "16.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "100540",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "531340",
            "lvrg_val": "-10.6177",
            "gear": "19.6000",
            "tmvl_val": "24.00",
            "invl_val": "16.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "100507",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "529040",
            "lvrg_val": "-10.6015",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "100407",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "514900",
            "lvrg_val": "-10.7188",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "100347",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "473340",
            "lvrg_val": "-10.7188",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "095709",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "472140",
            "lvrg_val": "-10.7387",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "095709",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "471730",
            "lvrg_val": "-10.7387",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "095709",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "431030",
            "lvrg_val": "-10.7387",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "094251",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "416030",
            "lvrg_val": "-10.7455",
            "gear": "19.6000",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "094209",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "414380",
            "lvrg_val": "-10.7290",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "094209",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "399380",
            "lvrg_val": "-10.7290",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "094134",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "358680",
            "lvrg_val": "-10.6168",
            "gear": "19.6000",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "094134",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "317980",
            "lvrg_val": "-10.6168",
            "gear": "19.6000",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "094021",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "302980",
            "lvrg_val": "-10.6006",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "092950",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "287980",
            "lvrg_val": "-10.8278",
            "gear": "19.5500",
            "tmvl_val": "22.00",
            "invl_val": "18.00",
            "prit": "102.3000",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "092945",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "287960",
            "lvrg_val": "-10.8278",
            "gear": "19.5500",
            "tmvl_val": "22.00",
            "invl_val": "18.00",
            "prit": "102.3000",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "091933",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "287950",
            "lvrg_val": "-10.8896",
            "gear": "19.6000",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "091930",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "232250",
            "lvrg_val": "-10.8896",
            "gear": "19.6000",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "091653",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "217250",
            "lvrg_val": "-10.7536",
            "gear": "19.6000",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "091652",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "176550",
            "lvrg_val": "-10.7536",
            "gear": "19.6000",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "091434",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "161550",
            "lvrg_val": "-10.5888",
            "gear": "19.5500",
            "tmvl_val": "24.00",
            "invl_val": "16.00",
            "prit": "102.3000",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "091432",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "160650",
            "lvrg_val": "-10.5888",
            "gear": "19.5500",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.3000",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "091314",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "145650",
            "lvrg_val": "-10.7370",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "091312",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "130650",
            "lvrg_val": "-10.7370",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "091006",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "128890",
            "lvrg_val": "-12.0998",
            "gear": "22.3400",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.3000",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "090814",
            "elw_prpr": "35",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-10",
            "prdy_ctrt": "-22.22",
            "acml_vol": "108910",
            "lvrg_val": "-10.5019",
            "gear": "19.6000",
            "tmvl_val": "19.00",
            "invl_val": "16.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "090800",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "108900",
            "lvrg_val": "-10.4962",
            "gear": "19.6000",
            "tmvl_val": "24.00",
            "invl_val": "16.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "090758",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "55720",
            "lvrg_val": "-10.4962",
            "gear": "19.6000",
            "tmvl_val": "24.00",
            "invl_val": "16.00",
            "prit": "102.0400",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "090729",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "55710",
            "lvrg_val": "-10.4801",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "090710",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "20010",
            "lvrg_val": "-10.4801",
            "gear": "19.5700",
            "tmvl_val": "23.00",
            "invl_val": "17.00",
            "prit": "102.1700",
            "apprch_rate": "0.00"
        },
        {
            "stck_cntg_hour": "090504",
            "elw_prpr": "40",
            "prdy_vrss_sign": "5",
            "prdy_vrss": "-5",
            "prdy_ctrt": "-11.11",
            "acml_vol": "10",
            "lvrg_val": "-9.2509",
            "gear": "17.4600",
            "tmvl_val": "25.00",
            "invl_val": "15.00",
            "prit": "101.7800",
            "apprch_rate": "0.00"
        }
    ],
    "rt_cd": "0",
    "msg_cd": "MCA00000",
    "msg1": "정상처리 되었습니다."
} |  |  |  |  |  |

> 원본 시트명: `ELW 투자지표추이(체결)`
