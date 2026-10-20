# 시트 원본 이름: 미국주식 실시간 체결가(FE)

| ◀ API 리스트 이동 | Unnamed: 1 | Unnamed: 2 | Unnamed: 3 | Unnamed: 4 | Unnamed: 5 | Unnamed: 6 |
| --- | --- | --- | --- | --- | --- | --- |
| 키움 REST API |  |  |  |  |  |  |
| API 정보 |  |  |  |  |  |  |
| 메뉴 위치 |  | 미국주식 > 실시간시세 > 미국주식 실시간 체결가(FE) |  |  |  |  |
| API 명 |  | 미국주식 실시간 체결가 |  |  |  |  |
| API ID |  | FE |  |  |  |  |
| 기본정보 |  |  |  |  |  |  |
| Method |  | POST |  |  |  |  |
| 운영 도메인 |  | wss://api.kiwoom.com:10000 |  |  |  |  |
| 모의투자 도메인 |  | wss://mockapi.kiwoom.com:10000 |  |  |  |  |
| URL |  | /api/us/websocket |  |  |  |  |
| Format |  | JSON |  |  |  |  |
| Content-Type |  | application/json;charset=UTF-8 |  |  |  |  |
| 개요 |  |  |  |  |  |  |
| - 미국주식 종목의 현재 체결가를 확인하는 API입니다.

- 미국주식 시세의 경우 개인 고객 대상으로 별도 신청 없이 나스닥 토탈뷰(실시간 시세)를 무료로 제공하고 있습니다.

- 유료 시세 서비스를 이용하시더라도 REST API의 경우 무료 시세로만 제공하고 있습니다. |  |  |  |  |  |  |
| Request |  |  |  |  |  |  |
| 구분 | Element | 한글명 | Type | Required | Length | Description |
| Body | trnm | 서비스명 | String | Y |  | REG : 등록 , REMOVE : 해지 |
|  | grp_no | 그룹번호 | String | Y |  |  |
|  | refresh | 기존등록유지여부 | String | Y |  | 등록(REG)시

기존유지안함 1:기존유지(Default)

 0일경우 기존등록한 item/type은 해지, 1일경우 기존등록한 item/type 유지

해지(REMOVE)시 값 불필요 |
|  | data | 실시간 등록 리스트 | List<Map> |  |  |  |
|  | - item | 실시간 등록 요소 | List<Map> | N |  | Map구조 {종목코드, 거래소코드, 국가구분} ex) item: [{"jmcode":"NVDA", "stex_tp":"ND"}] |
|  | - type | 실시간 항목 | String | Y |  | TR 명(0A,0B....) |
| Response |  |  |  |  |  |  |
| 구분 | Element | 한글명 | Type | Required | Length | Description |
| Body | return_code | 결과코드 | String | N |  | 통신결과에대한 코드
(등록,해지요청시에만 값 전송 0:정상,1:오류 , 데이터 실시간 수신시 미전송) |
|  | return_msg | 결과메시지 | String | N |  | 통신결과에대한메시지 |
|  | trnm | 서비스명 | String | N |  | 등록,해지요청시 요청값 반환 , 실시간수신시 REAL 반환 |
|  | data | 실시간 등록리스트 | List<Map> | N |  |  |
|  | - type | 실시간항목 | String | N |  | TR 명(0A,0B....) |
|  | - name | 실시간 항목명 | String | N |  |  |
|  | - stexTp | 거래소구분 | String | N |  |  |
|  | - item | 실시간 등록 요소 | String | N |  | 종목코드 |
|  | - values | 실시간 값 리스트 | Map | N |  |  |
|  | - - 10 | 현재가 | String | N |  |  |
|  | - - 11 | 전일대비 | String | N |  |  |
|  | - - 12 | 등락율 | String | N |  |  |
|  | - - 13 | 누적거래량 | String | N |  |  |
|  | - - 14 | 누적거래대금 | String | N |  |  |
|  | - - 15 | 체결량 | String | N |  |  |
|  | - - 16 | 시가 | String | N |  |  |
|  | - - 17 | 고가 | String | N |  |  |
|  | - - 18 | 저가 | String | N |  |  |
|  | - - 20 | 시간 | String | N |  |  |
|  | - - 22 | 체결일자 | String | N |  |  |
|  | - - 25 | 전일대비기호 | String | N |  |  |
|  | - - 27 | (최우선)매도호가 | String | N |  |  |
|  | - - 28 | (최우선)매수호가 | String | N |  |  |
|  | - - 30 | 전일거래량대비(비율) | String | N |  |  |
|  | - - 228 | 체결강도 | String | N |  |  |
|  | - - 290 | 장구분 | String | N |  | 0: 정규장, 1: 프리마켓, 2: 애프터마켓, 4: 주간거래 |
|  | - - 51020 | 현지 체결시간 | String | N |  |  |
| Request Example |  |  |  |  |  |  |
| {
    "trnm": "REG",
    "grp_no": "1",
    "refresh": "1",
    "data": [
        {
            "item": [
                {
                    "jmcode": "NVDA",
                    "stex_tp": "ND"
                }
            ],
            "type": [
                "FE"
            ]
        }
    ]
} |  |  |  |  |  |  |
| Response Example |  |  |  |  |  |  |
| {
    "data": [
        {
            "values": {
                "10": "+198.5000",
                "11": "+3.5300",
                "12": "+1.81",
                "13": "166476665",
                "14": "36384473.963000",
                "15": "+15",
                "16": "+197.2400",
                "17": "+200.6300",
                "18": "+195.1100",
                "20": "215300",
                "22": "20260630",
                "25": "2",
                "27": "+198.5400",
                "28": "+198.4800",
                "30": "+11.85",
                "228": "500.00",
                "290": "4",
                "51020": "215300"
            },
            "type": "FE",
            "name": "미국체결",
            "item": "NVDA",
            "stexTp": "ND"
        }
    ],
    "trnm": "REAL"
} |  |  |  |  |  |  |
