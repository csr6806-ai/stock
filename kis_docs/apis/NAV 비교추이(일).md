# NAV 비교추이(일)

- **API ID**: `v1_국내주식-071`

- **API 통신방식**: `REST`
- **메뉴 위치**: `[국내주식] 기본시세`
- **HTTP Method**: `GET`
- **URL 명**: `/uapi/etfetn/v1/quotations/nav-comparison-daily-trend`
- **실전 TR_ID**: `FHPST02440200`
- **모의 TR_ID**: `모의투자 미지원`

## 개요

NAV 비교추이(일) API입니다.
한국투자 HTS(eFriend Plus) &gt; [0244] ETF/ETN 비교추이(NAV/IIV) 좌측 화면 "일별" 비교추이 기능을 API로 개발한 사항으로, 해당 화면을 참고하시면 기능을 이해하기 쉽습니다.
실전계좌의 경우, 한 번의 호출에 최대 100건까지 확인 가능합니다.

## Request Header

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |
| content-type | 컨텐츠타입 | string | Y | 40 | application/json; charset=utf-8 |
| authorization | 접근토큰 | string | Y | 350 | OAuth 토큰이 필요한 API 경우 발급한 Access token  일반고객(Access token 유효기간 1일, OAuth 2.0의 Client Credentials Grant 절차를 준용)  법인(Access token 유효기간 3개월, Refresh token 유효기간 1년, OAuth 2.0의 Authorization Code Grant 절차 |
| appkey | 앱키 | string | Y | 36 | 한국투자증권 홈페이지에서 발급받은 appkey (절대 노출되지 않도록 주의해주세요.) |
| appsecret | 앱시크릿키 | string | Y | 180 | 한국투자증권 홈페이지에서 발급받은 appkey (절대 노출되지 않도록 주의해주세요.) |
| personalseckey | 고객식별키 | string | N | 180 | [법인 필수] 제휴사 회원 관리를 위한 고객식별키 |
| tr_id | 거래ID | string | Y | 13 | FHPST02440200 |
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
| fid_cond_mrkt_div_code | FID 조건 시장 분류 코드 | string | Y | 2 | J 입력 |
| fid_input_iscd | FID 입력 종목코드 | string | Y | 12 | 종목코드 (6자리) |
| fid_input_date_1 | FID 입력 날짜1 | string | Y | 10 | 조회 시작일자 (ex. 20240101) |
| fid_input_date_2 | FID 입력 날짜2 | string | Y | 10 | 조회 종료일자 (ex. 20240220) |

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
| stck_bsop_date | 주식 영업 일자 | string | Y | 8 |  |
| stck_clpr | 주식 종가 | string | Y | 10 |  |
| prdy_vrss | 전일 대비 | string | Y | 10 |  |
| prdy_vrss_sign | 전일 대비 부호 | string | Y | 1 |  |
| prdy_ctrt | 전일 대비율 | string | Y | 82 |  |
| acml_vol | 누적 거래량 | string | Y | 18 |  |
| cntg_vol | 체결 거래량 | string | Y | 18 |  |
| dprt | 괴리율 | string | Y | 82 |  |
| nav_vrss_prpr | NAV 대비 현재가 | string | Y | 112 |  |
| nav | NAV | string | Y | 112 |  |
| nav_prdy_vrss_sign | NAV 전일 대비 부호 | string | Y | 1 |  |
| nav_prdy_vrss | NAV 전일 대비 | string | Y | 112 |  |
| nav_prdy_ctrt | NAV 전일 대비율 | string | Y | 84 |  |
| {
"fid_cond_mrkt_div_code":"J",
"fid_input_iscd":"069500",
"fid_input_date_1":"20240101",
"fid_input_date_2":"20240220"
} |  |  |  |  |  |
| {
    "output": [
        {
            "stck_bsop_date": "20240220",
            "stck_clpr": "35875",
            "prdy_vrss": "-425",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-1.17",
            "acml_vol": "6441149",
            "cntg_vol": "",
            "dprt": "-0.21",
            "nav_vrss_prpr": "-77.09",
            "nav": "35952.09",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-400.32",
            "nav_prdy_ctrt": "-1.10"
        },
        {
            "stck_bsop_date": "20240219",
            "stck_clpr": "36300",
            "prdy_vrss": "560",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.57",
            "acml_vol": "6673013",
            "cntg_vol": "",
            "dprt": "-0.14",
            "nav_vrss_prpr": "-52.41",
            "nav": "36352.41",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "536.42",
            "nav_prdy_ctrt": "1.50"
        },
        {
            "stck_bsop_date": "20240216",
            "stck_clpr": "35740",
            "prdy_vrss": "355",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.00",
            "acml_vol": "7035777",
            "cntg_vol": "",
            "dprt": "-0.21",
            "nav_vrss_prpr": "-75.99",
            "nav": "35815.99",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "432.75",
            "nav_prdy_ctrt": "1.22"
        },
        {
            "stck_bsop_date": "20240215",
            "stck_clpr": "35385",
            "prdy_vrss": "-50",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.14",
            "acml_vol": "6137814",
            "cntg_vol": "",
            "dprt": "0.00",
            "nav_vrss_prpr": "1.76",
            "nav": "35383.24",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-147.98",
            "nav_prdy_ctrt": "-0.42"
        },
        {
            "stck_bsop_date": "20240214",
            "stck_clpr": "35435",
            "prdy_vrss": "-490",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-1.36",
            "acml_vol": "7163970",
            "cntg_vol": "",
            "dprt": "-0.27",
            "nav_vrss_prpr": "-96.22",
            "nav": "35531.22",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-468.25",
            "nav_prdy_ctrt": "-1.30"
        },
        {
            "stck_bsop_date": "20240213",
            "stck_clpr": "35925",
            "prdy_vrss": "435",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.23",
            "acml_vol": "6108254",
            "cntg_vol": "",
            "dprt": "-0.21",
            "nav_vrss_prpr": "-74.47",
            "nav": "35999.47",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "407.86",
            "nav_prdy_ctrt": "1.15"
        },
        {
            "stck_bsop_date": "20240208",
            "stck_clpr": "35490",
            "prdy_vrss": "40",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.11",
            "acml_vol": "6259742",
            "cntg_vol": "",
            "dprt": "-0.29",
            "nav_vrss_prpr": "-101.61",
            "nav": "35591.61",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "109.10",
            "nav_prdy_ctrt": "0.31"
        },
        {
            "stck_bsop_date": "20240207",
            "stck_clpr": "35450",
            "prdy_vrss": "495",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.42",
            "acml_vol": "7548365",
            "cntg_vol": "",
            "dprt": "-0.09",
            "nav_vrss_prpr": "-32.51",
            "nav": "35482.51",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "447.69",
            "nav_prdy_ctrt": "1.28"
        },
        {
            "stck_bsop_date": "20240206",
            "stck_clpr": "34955",
            "prdy_vrss": "-135",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.38",
            "acml_vol": "9454374",
            "cntg_vol": "",
            "dprt": "-0.23",
            "nav_vrss_prpr": "-79.82",
            "nav": "35034.82",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-140.20",
            "nav_prdy_ctrt": "-0.40"
        },
        {
            "stck_bsop_date": "20240205",
            "stck_clpr": "35090",
            "prdy_vrss": "-430",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-1.21",
            "acml_vol": "11378063",
            "cntg_vol": "",
            "dprt": "-0.24",
            "nav_vrss_prpr": "-85.02",
            "nav": "35175.02",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-427.65",
            "nav_prdy_ctrt": "-1.20"
        },
        {
            "stck_bsop_date": "20240202",
            "stck_clpr": "35520",
            "prdy_vrss": "1110",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "3.23",
            "acml_vol": "11476191",
            "cntg_vol": "",
            "dprt": "-0.23",
            "nav_vrss_prpr": "-82.67",
            "nav": "35602.67",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "1106.53",
            "nav_prdy_ctrt": "3.21"
        },
        {
            "stck_bsop_date": "20240201",
            "stck_clpr": "34410",
            "prdy_vrss": "580",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.71",
            "acml_vol": "7021653",
            "cntg_vol": "",
            "dprt": "-0.25",
            "nav_vrss_prpr": "-86.14",
            "nav": "34496.14",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "608.63",
            "nav_prdy_ctrt": "1.80"
        },
        {
            "stck_bsop_date": "20240131",
            "stck_clpr": "33830",
            "prdy_vrss": "-165",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.49",
            "acml_vol": "8485416",
            "cntg_vol": "",
            "dprt": "-0.17",
            "nav_vrss_prpr": "-57.51",
            "nav": "33887.51",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-124.46",
            "nav_prdy_ctrt": "-0.37"
        },
        {
            "stck_bsop_date": "20240130",
            "stck_clpr": "33995",
            "prdy_vrss": "-60",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.18",
            "acml_vol": "7939707",
            "cntg_vol": "",
            "dprt": "-0.05",
            "nav_vrss_prpr": "-16.97",
            "nav": "34011.97",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-38.87",
            "nav_prdy_ctrt": "-0.11"
        },
        {
            "stck_bsop_date": "20240129",
            "stck_clpr": "34054",
            "prdy_vrss": "398",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.19",
            "acml_vol": "4283579",
            "cntg_vol": "",
            "dprt": "0.29",
            "nav_vrss_prpr": "3.16",
            "nav": "34050.84",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "267.74",
            "nav_prdy_ctrt": "0.79"
        },
        {
            "stck_bsop_date": "20240126",
            "stck_clpr": "33656",
            "prdy_vrss": "59",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.18",
            "acml_vol": "4543490",
            "cntg_vol": "",
            "dprt": "-0.10",
            "nav_vrss_prpr": "-127.10",
            "nav": "33783.10",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "42.30",
            "nav_prdy_ctrt": "0.13"
        },
        {
            "stck_bsop_date": "20240125",
            "stck_clpr": "33596",
            "prdy_vrss": "39",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.12",
            "acml_vol": "7370595",
            "cntg_vol": "",
            "dprt": "-0.15",
            "nav_vrss_prpr": "-144.80",
            "nav": "33740.80",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "52.50",
            "nav_prdy_ctrt": "0.16"
        },
        {
            "stck_bsop_date": "20240124",
            "stck_clpr": "33556",
            "prdy_vrss": "-129",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.38",
            "acml_vol": "5469085",
            "cntg_vol": "",
            "dprt": "-0.11",
            "nav_vrss_prpr": "-132.30",
            "nav": "33688.30",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-167.19",
            "nav_prdy_ctrt": "-0.49"
        },
        {
            "stck_bsop_date": "20240123",
            "stck_clpr": "33686",
            "prdy_vrss": "174",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.52",
            "acml_vol": "4518601",
            "cntg_vol": "",
            "dprt": "-0.22",
            "nav_vrss_prpr": "-169.49",
            "nav": "33855.49",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "232.50",
            "nav_prdy_ctrt": "0.69"
        },
        {
            "stck_bsop_date": "20240122",
            "stck_clpr": "33511",
            "prdy_vrss": "34",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.10",
            "acml_vol": "6779930",
            "cntg_vol": "",
            "dprt": "-0.05",
            "nav_vrss_prpr": "-111.99",
            "nav": "33622.99",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-33.56",
            "nav_prdy_ctrt": "-0.10"
        },
        {
            "stck_bsop_date": "20240119",
            "stck_clpr": "33476",
            "prdy_vrss": "493",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.50",
            "acml_vol": "8228124",
            "cntg_vol": "",
            "dprt": "-0.26",
            "nav_vrss_prpr": "-180.55",
            "nav": "33656.55",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "585.07",
            "nav_prdy_ctrt": "1.77"
        },
        {
            "stck_bsop_date": "20240118",
            "stck_clpr": "32982",
            "prdy_vrss": "154",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.47",
            "acml_vol": "13010124",
            "cntg_vol": "",
            "dprt": "0.01",
            "nav_vrss_prpr": "-89.48",
            "nav": "33071.48",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "102.06",
            "nav_prdy_ctrt": "0.31"
        },
        {
            "stck_bsop_date": "20240117",
            "stck_clpr": "32828",
            "prdy_vrss": "-822",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-2.44",
            "acml_vol": "13805092",
            "cntg_vol": "",
            "dprt": "-0.15",
            "nav_vrss_prpr": "-141.42",
            "nav": "32969.42",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-864.88",
            "nav_prdy_ctrt": "-2.56"
        },
        {
            "stck_bsop_date": "20240116",
            "stck_clpr": "33651",
            "prdy_vrss": "-468",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-1.37",
            "acml_vol": "6009593",
            "cntg_vol": "",
            "dprt": "-0.26",
            "nav_vrss_prpr": "-183.30",
            "nav": "33834.30",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-452.30",
            "nav_prdy_ctrt": "-1.32"
        },
        {
            "stck_bsop_date": "20240115",
            "stck_clpr": "34119",
            "prdy_vrss": "144",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.43",
            "acml_vol": "6335725",
            "cntg_vol": "",
            "dprt": "-0.21",
            "nav_vrss_prpr": "-167.60",
            "nav": "34286.60",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "102.68",
            "nav_prdy_ctrt": "0.30"
        },
        {
            "stck_bsop_date": "20240112",
            "stck_clpr": "33975",
            "prdy_vrss": "-329",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.96",
            "acml_vol": "8112877",
            "cntg_vol": "",
            "dprt": "-0.33",
            "nav_vrss_prpr": "-208.92",
            "nav": "34183.92",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-209.94",
            "nav_prdy_ctrt": "-0.61"
        },
        {
            "stck_bsop_date": "20240111",
            "stck_clpr": "34304",
            "prdy_vrss": "54",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.16",
            "acml_vol": "5419064",
            "cntg_vol": "",
            "dprt": "0.02",
            "nav_vrss_prpr": "-89.86",
            "nav": "34393.86",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-36.03",
            "nav_prdy_ctrt": "-0.10"
        },
        {
            "stck_bsop_date": "20240110",
            "stck_clpr": "34249",
            "prdy_vrss": "-378",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-1.09",
            "acml_vol": "4018306",
            "cntg_vol": "",
            "dprt": "-0.25",
            "nav_vrss_prpr": "-180.89",
            "nav": "34429.89",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-317.89",
            "nav_prdy_ctrt": "-0.91"
        },
        {
            "stck_bsop_date": "20240109",
            "stck_clpr": "34628",
            "prdy_vrss": "-129",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.37",
            "acml_vol": "7533350",
            "cntg_vol": "",
            "dprt": "-0.07",
            "nav_vrss_prpr": "-119.78",
            "nav": "34747.78",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-174.39",
            "nav_prdy_ctrt": "-0.50"
        },
        {
            "stck_bsop_date": "20240108",
            "stck_clpr": "34758",
            "prdy_vrss": "-114",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.33",
            "acml_vol": "5377681",
            "cntg_vol": "",
            "dprt": "-0.19",
            "nav_vrss_prpr": "-164.17",
            "nav": "34922.17",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-164.17",
            "nav_prdy_ctrt": "-0.47"
        },
        {
            "stck_bsop_date": "20240105",
            "stck_clpr": "34872",
            "prdy_vrss": "-99",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.29",
            "acml_vol": "6681806",
            "cntg_vol": "",
            "dprt": "-0.33",
            "nav_vrss_prpr": "-214.34",
            "nav": "35086.34",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-85.10",
            "nav_prdy_ctrt": "-0.24"
        },
        {
            "stck_bsop_date": "20240104",
            "stck_clpr": "34972",
            "prdy_vrss": "-309",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.88",
            "acml_vol": "8904699",
            "cntg_vol": "",
            "dprt": "-0.29",
            "nav_vrss_prpr": "-199.44",
            "nav": "35171.44",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-315.36",
            "nav_prdy_ctrt": "-0.89"
        },
        {
            "stck_bsop_date": "20240103",
            "stck_clpr": "35281",
            "prdy_vrss": "-1007",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-2.78",
            "acml_vol": "8122576",
            "cntg_vol": "",
            "dprt": "-0.30",
            "nav_vrss_prpr": "-205.80",
            "nav": "35486.80",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-936.81",
            "nav_prdy_ctrt": "-2.57"
        },
        {
            "stck_bsop_date": "20240102",
            "stck_clpr": "36288",
            "prdy_vrss": "219",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.61",
            "acml_vol": "7440266",
            "cntg_vol": "",
            "dprt": "-0.09",
            "nav_vrss_prpr": "-135.61",
            "nav": "36423.61",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "253.99",
            "nav_prdy_ctrt": "0.70"
        },
        {
            "stck_bsop_date": "20231228",
            "stck_clpr": "36069",
            "prdy_vrss": "583",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.64",
            "acml_vol": "10612352",
            "cntg_vol": "",
            "dprt": "0.00",
            "nav_vrss_prpr": "-100.62",
            "nav": "36169.62",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "557.43",
            "nav_prdy_ctrt": "1.57"
        },
        {
            "stck_bsop_date": "20231227",
            "stck_clpr": "35486",
            "prdy_vrss": "388",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.11",
            "acml_vol": "10990385",
            "cntg_vol": "",
            "dprt": "-0.08",
            "nav_vrss_prpr": "-126.19",
            "nav": "35612.19",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "443.80",
            "nav_prdy_ctrt": "1.26"
        },
        {
            "stck_bsop_date": "20231226",
            "stck_clpr": "35097",
            "prdy_vrss": "144",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.41",
            "acml_vol": "2674516",
            "cntg_vol": "",
            "dprt": "0.08",
            "nav_vrss_prpr": "-71.39",
            "nav": "35168.39",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "126.07",
            "nav_prdy_ctrt": "0.36"
        },
        {
            "stck_bsop_date": "20231222",
            "stck_clpr": "34952",
            "prdy_vrss": "109",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.31",
            "acml_vol": "3164234",
            "cntg_vol": "",
            "dprt": "0.02",
            "nav_vrss_prpr": "-90.32",
            "nav": "35042.32",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "37.36",
            "nav_prdy_ctrt": "0.11"
        },
        {
            "stck_bsop_date": "20231221",
            "stck_clpr": "34842",
            "prdy_vrss": "-229",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.65",
            "acml_vol": "6328185",
            "cntg_vol": "",
            "dprt": "-0.19",
            "nav_vrss_prpr": "-162.96",
            "nav": "35004.96",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-132.38",
            "nav_prdy_ctrt": "-0.38"
        },
        {
            "stck_bsop_date": "20231220",
            "stck_clpr": "35072",
            "prdy_vrss": "663",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.93",
            "acml_vol": "9429470",
            "cntg_vol": "",
            "dprt": "0.09",
            "nav_vrss_prpr": "-65.34",
            "nav": "35137.34",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "618.66",
            "nav_prdy_ctrt": "1.79"
        },
        {
            "stck_bsop_date": "20231219",
            "stck_clpr": "34409",
            "prdy_vrss": "29",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.09",
            "acml_vol": "5026536",
            "cntg_vol": "",
            "dprt": "-0.04",
            "nav_vrss_prpr": "-109.68",
            "nav": "34518.68",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "44.10",
            "nav_prdy_ctrt": "0.13"
        },
        {
            "stck_bsop_date": "20231218",
            "stck_clpr": "34379",
            "prdy_vrss": "109",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.32",
            "acml_vol": "4144760",
            "cntg_vol": "",
            "dprt": "0.00",
            "nav_vrss_prpr": "-95.58",
            "nav": "34474.58",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-48.04",
            "nav_prdy_ctrt": "-0.14"
        },
        {
            "stck_bsop_date": "20231215",
            "stck_clpr": "34269",
            "prdy_vrss": "194",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.57",
            "acml_vol": "6278790",
            "cntg_vol": "",
            "dprt": "-0.46",
            "nav_vrss_prpr": "-253.62",
            "nav": "34522.62",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "267.35",
            "nav_prdy_ctrt": "0.78"
        },
        {
            "stck_bsop_date": "20231214",
            "stck_clpr": "34074",
            "prdy_vrss": "408",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.21",
            "acml_vol": "8817261",
            "cntg_vol": "",
            "dprt": "-0.25",
            "nav_vrss_prpr": "-181.27",
            "nav": "34255.27",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "463.50",
            "nav_prdy_ctrt": "1.37"
        },
        {
            "stck_bsop_date": "20231213",
            "stck_clpr": "33666",
            "prdy_vrss": "-329",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.97",
            "acml_vol": "3999100",
            "cntg_vol": "",
            "dprt": "-0.09",
            "nav_vrss_prpr": "-125.77",
            "nav": "33791.77",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-309.47",
            "nav_prdy_ctrt": "-0.91"
        },
        {
            "stck_bsop_date": "20231212",
            "stck_clpr": "33995",
            "prdy_vrss": "139",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.41",
            "acml_vol": "11182364",
            "cntg_vol": "",
            "dprt": "-0.03",
            "nav_vrss_prpr": "-106.24",
            "nav": "34101.24",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "186.45",
            "nav_prdy_ctrt": "0.55"
        },
        {
            "stck_bsop_date": "20231211",
            "stck_clpr": "33855",
            "prdy_vrss": "114",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.34",
            "acml_vol": "7051429",
            "cntg_vol": "",
            "dprt": "0.10",
            "nav_vrss_prpr": "-59.79",
            "nav": "33914.79",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "133.04",
            "nav_prdy_ctrt": "0.39"
        },
        {
            "stck_bsop_date": "20231208",
            "stck_clpr": "33740",
            "prdy_vrss": "483",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.45",
            "acml_vol": "8622554",
            "cntg_vol": "",
            "dprt": "0.16",
            "nav_vrss_prpr": "-41.75",
            "nav": "33781.75",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "393.25",
            "nav_prdy_ctrt": "1.18"
        },
        {
            "stck_bsop_date": "20231207",
            "stck_clpr": "33257",
            "prdy_vrss": "-129",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.39",
            "acml_vol": "9708274",
            "cntg_vol": "",
            "dprt": "-0.12",
            "nav_vrss_prpr": "-131.50",
            "nav": "33388.50",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-80.08",
            "nav_prdy_ctrt": "-0.24"
        },
        {
            "stck_bsop_date": "20231206",
            "stck_clpr": "33386",
            "prdy_vrss": "109",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.33",
            "acml_vol": "7842575",
            "cntg_vol": "",
            "dprt": "0.03",
            "nav_vrss_prpr": "-82.58",
            "nav": "33468.58",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "60.53",
            "nav_prdy_ctrt": "0.18"
        },
        {
            "stck_bsop_date": "20231205",
            "stck_clpr": "33277",
            "prdy_vrss": "-368",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-1.10",
            "acml_vol": "4362025",
            "cntg_vol": "",
            "dprt": "-0.11",
            "nav_vrss_prpr": "-131.05",
            "nav": "33408.05",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-331.44",
            "nav_prdy_ctrt": "-0.98"
        },
        {
            "stck_bsop_date": "20231204",
            "stck_clpr": "33646",
            "prdy_vrss": "169",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.51",
            "acml_vol": "6753956",
            "cntg_vol": "",
            "dprt": "0.00",
            "nav_vrss_prpr": "-93.49",
            "nav": "33739.49",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "134.45",
            "nav_prdy_ctrt": "0.40"
        },
        {
            "stck_bsop_date": "20231201",
            "stck_clpr": "33476",
            "prdy_vrss": "-383",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-1.13",
            "acml_vol": "5002078",
            "cntg_vol": "",
            "dprt": "-0.10",
            "nav_vrss_prpr": "-129.04",
            "nav": "33605.04",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-363.63",
            "nav_prdy_ctrt": "-1.07"
        },
        {
            "stck_bsop_date": "20231130",
            "stck_clpr": "33860",
            "prdy_vrss": "194",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.58",
            "acml_vol": "6853984",
            "cntg_vol": "",
            "dprt": "-0.04",
            "nav_vrss_prpr": "-108.67",
            "nav": "33968.67",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "181.26",
            "nav_prdy_ctrt": "0.54"
        },
        {
            "stck_bsop_date": "20231129",
            "stck_clpr": "33666",
            "prdy_vrss": "-109",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.32",
            "acml_vol": "3321521",
            "cntg_vol": "",
            "dprt": "-0.08",
            "nav_vrss_prpr": "-121.41",
            "nav": "33787.41",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-90.00",
            "nav_prdy_ctrt": "-0.27"
        },
        {
            "stck_bsop_date": "20231128",
            "stck_clpr": "33775",
            "prdy_vrss": "383",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.15",
            "acml_vol": "4282814",
            "cntg_vol": "",
            "dprt": "-0.02",
            "nav_vrss_prpr": "-102.41",
            "nav": "33877.41",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "385.31",
            "nav_prdy_ctrt": "1.15"
        },
        {
            "stck_bsop_date": "20231127",
            "stck_clpr": "33391",
            "prdy_vrss": "-39",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.12",
            "acml_vol": "4330338",
            "cntg_vol": "",
            "dprt": "-0.02",
            "nav_vrss_prpr": "-101.10",
            "nav": "33492.10",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-33.37",
            "nav_prdy_ctrt": "-0.10"
        },
        {
            "stck_bsop_date": "20231124",
            "stck_clpr": "33431",
            "prdy_vrss": "-264",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.78",
            "acml_vol": "4927288",
            "cntg_vol": "",
            "dprt": "-0.00",
            "nav_vrss_prpr": "-94.47",
            "nav": "33525.47",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-292.15",
            "nav_prdy_ctrt": "-0.86"
        },
        {
            "stck_bsop_date": "20231123",
            "stck_clpr": "33695",
            "prdy_vrss": "4",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.01",
            "acml_vol": "4829299",
            "cntg_vol": "",
            "dprt": "-0.08",
            "nav_vrss_prpr": "-122.62",
            "nav": "33817.62",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "10.88",
            "nav_prdy_ctrt": "0.03"
        },
        {
            "stck_bsop_date": "20231122",
            "stck_clpr": "33691",
            "prdy_vrss": "59",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.18",
            "acml_vol": "5625954",
            "cntg_vol": "",
            "dprt": "-0.06",
            "nav_vrss_prpr": "-115.74",
            "nav": "33806.74",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "23.43",
            "nav_prdy_ctrt": "0.07"
        },
        {
            "stck_bsop_date": "20231121",
            "stck_clpr": "33631",
            "prdy_vrss": "159",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.48",
            "acml_vol": "7282929",
            "cntg_vol": "",
            "dprt": "-0.17",
            "nav_vrss_prpr": "-152.31",
            "nav": "33783.31",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "235.05",
            "nav_prdy_ctrt": "0.70"
        },
        {
            "stck_bsop_date": "20231120",
            "stck_clpr": "33471",
            "prdy_vrss": "264",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "0.80",
            "acml_vol": "7447159",
            "cntg_vol": "",
            "dprt": "0.05",
            "nav_vrss_prpr": "-77.26",
            "nav": "33548.26",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "216.76",
            "nav_prdy_ctrt": "0.65"
        },
        {
            "stck_bsop_date": "20231117",
            "stck_clpr": "33207",
            "prdy_vrss": "-169",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.51",
            "acml_vol": "6027534",
            "cntg_vol": "",
            "dprt": "-0.09",
            "nav_vrss_prpr": "-124.50",
            "nav": "33331.50",
            "nav_prdy_vrss_sign": "5",
            "nav_prdy_vrss": "-225.76",
            "nav_prdy_ctrt": "-0.67"
        },
        {
            "stck_bsop_date": "20231116",
            "stck_clpr": "33376",
            "prdy_vrss": "-24",
            "prdy_vrss_sign": "5",
            "prdy_ctrt": "-0.07",
            "acml_vol": "5482070",
            "cntg_vol": "",
            "dprt": "-0.26",
            "nav_vrss_prpr": "-181.26",
            "nav": "33557.26",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "35.17",
            "nav_prdy_ctrt": "0.10"
        },
        {
            "stck_bsop_date": "20231115",
            "stck_clpr": "33401",
            "prdy_vrss": "708",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "2.17",
            "acml_vol": "9706175",
            "cntg_vol": "",
            "dprt": "-0.08",
            "nav_vrss_prpr": "-121.09",
            "nav": "33522.09",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "739.73",
            "nav_prdy_ctrt": "2.26"
        },
        {
            "stck_bsop_date": "20231114",
            "stck_clpr": "32693",
            "prdy_vrss": "334",
            "prdy_vrss_sign": "2",
            "prdy_ctrt": "1.03",
            "acml_vol": "4723626",
            "cntg_vol": "",
            "dprt": "0.01",
            "nav_vrss_prpr": "-89.36",
            "nav": "32782.36",
            "nav_prdy_vrss_sign": "2",
            "nav_prdy_vrss": "327.59",
            "nav_prdy_ctrt": "1.01"
        },
        {
            "stck_bsop_date": "20231113",
            "stck_clpr": "32359",
            "prdy_vrss": "-24",
            "prdy_vrss_sign": "5", |  |  |  |  |  |

> 원본 시트명: `NAV 비교추이(일)`
