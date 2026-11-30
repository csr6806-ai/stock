# KRX야간옵션 실시간체결가

- **API ID**: `실시간-032`

- **API 통신방식**: `WEBSOCKET`
- **메뉴 위치**: `[국내선물옵션] 실시간시세`
- **HTTP Method**: `POST`
- **URL 명**: `/tryitout/H0EUCNT0`
- **실전 TR_ID**: `H0EUCNT0`
- **모의 TR_ID**: `모의투자 미지원`
- **실전 Domain**: `ws://ops.koreainvestment.com:21000`
- **모의 Domain**: `모의투자 미지원`

## 개요

[참고자료]

실시간시세(웹소켓) 파이썬 샘플코드는 한국투자증권 Github 참고 부탁드립니다.
https://github.com/koreainvestment/open-trading-api/tree/main/examples_user/domestic_futureoption

실시간시세(웹소켓) API 사용방법에 대한 자세한 설명은 한국투자증권 Wikidocs 참고 부탁드립니다.
https://wikidocs.net/book/7847 (국내주식, 해외주식 내용 참고)

시세조회 가능한 종목코드 목록은 API문서 &gt; 종목정보파일 에서 확인하실 수 있습니다. ( 헤더파일 및 정제코드 참고)

## Request Header

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |
| approval_key | 웹소켓 접속키 | string | Y | 36 | 실시간 (웹소켓) 접속키 발급 API(/oauth2/Approval)를 사용하여 발급받은 웹소켓 접속키 |
| custtype | 고객 타입 | string | Y | 1 | B : 법인 / P : 개인 |
| tr_type | 등록/해제 | string | Y | 1 | 1: 등록, 2:해제 |
| content-type | 컨텐츠타입 | string | Y | 20 | utf-8 |

## Request Body

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |
| tr_id | 거래ID | string | Y | 2 | H0EUCNT0 |
| tr_key | 구분값 | string | Y | 12 | 야간옵션 종목코드 |

## Response Header

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |

## Response Body

| Element | 한글명 | Type | 필수 | Length | 설명 |
| --- | --- | --- | --- | --- | --- |
| OPTN_SHRN_ISCD | 옵션단축종목코드 | string | Y | 9 |  |
| BSOP_HOUR | 영업시간 | string | Y | 6 |  |
| OPTN_PRPR | 옵션현재가 | string | Y | 1 |  |
| PRDY_VRSS_SIGN | 전일대비부호 | string | Y | 1 |  |
| OPTN_PRDY_VRSS | 옵션전일대비 | string | Y | 1 |  |
| PRDY_CTRT | 전일대비율 | string | Y | 1 |  |
| OPTN_OPRC | 옵션시가2 | string | Y | 1 |  |
| OPTN_HGPR | 옵션최고가 | string | Y | 1 |  |
| OPTN_LWPR | 옵션최저가 | string | Y | 1 |  |
| LAST_CNQN | 최종거래량 | string | Y | 1 |  |
| ACML_VOL | 누적거래량 | string | Y | 1 |  |
| ACML_TR_PBMN | 누적거래대금 | string | Y | 1 |  |
| HTS_THPR | HTS이론가 | string | Y | 1 |  |
| HTS_OTST_STPL_QTY | HTS미결제약정수량 | string | Y | 1 |  |
| OTST_STPL_QTY_ICDC | 미결제약정수량증감 | string | Y | 1 |  |
| OPRC_HOUR | 시가시간 | string | Y | 6 |  |
| OPRC_VRSS_PRPR_SIGN | 시가2대비현재가부호 | string | Y | 1 |  |
| OPRC_VRSS_NMIX_PRPR | 시가대비지수현재가 | string | Y | 1 |  |
| HGPR_HOUR | 최고가시간 | string | Y | 6 |  |
| HGPR_VRSS_PRPR_SIGN | 최고가대비현재가부호 | string | Y | 1 |  |
| HGPR_VRSS_NMIX_PRPR | 최고가대비지수현재가 | string | Y | 1 |  |
| LWPR_HOUR | 최저가시간 | string | Y | 6 |  |
| LWPR_VRSS_PRPR_SIGN | 최저가대비현재가부호 | string | Y | 1 |  |
| LWPR_VRSS_NMIX_PRPR | 최저가대비지수현재가 | string | Y | 1 |  |
| SHNU_RATE | 매수2비율 | string | Y | 1 |  |
| PRMM_VAL | 프리미엄값 | string | Y | 1 |  |
| INVL_VAL | 내재가치값 | string | Y | 1 |  |
| TMVL_VAL | 시간가치값 | string | Y | 1 |  |
| DELTA | 델타 | string | Y | 1 |  |
| GAMA | 감마 | string | Y | 1 |  |
| VEGA | 베가 | string | Y | 1 |  |
| THETA | 세타 | string | Y | 1 |  |
| RHO | 로우 | string | Y | 1 |  |
| HTS_INTS_VLTL | HTS내재변동성 | string | Y | 1 |  |
| ESDG | 괴리도 | string | Y | 1 |  |
| OTST_STPL_RGBF_QTY_ICDC | 미결제약정직전수량증감 | string | Y | 1 |  |
| THPR_BASIS | 이론베이시스 | string | Y | 1 |  |
| UNAS_HIST_VLTL | 역사적변동성 | string | Y | 1 |  |
| CTTR | 체결강도 | string | Y | 1 |  |
| DPRT | 괴리율 | string | Y | 1 |  |
| MRKT_BASIS | 시장베이시스 | string | Y | 1 |  |
| OPTN_ASKP1 | 옵션매도호가1 | string | Y | 1 |  |
| OPTN_BIDP1 | 옵션매수호가1 | string | Y | 1 |  |
| ASKP_RSQN1 | 매도호가잔량1 | string | Y | 1 |  |
| BIDP_RSQN1 | 매수호가잔량1 | string | Y | 1 |  |
| SELN_CNTG_CSNU | 매도체결건수 | string | Y | 1 |  |
| SHNU_CNTG_CSNU | 매수체결건수 | string | Y | 1 |  |
| NTBY_CNTG_CSNU | 순매수체결건수 | string | Y | 1 |  |
| SELN_CNTG_SMTN | 총매도수량 | string | Y | 1 |  |
| SHNU_CNTG_SMTN | 총매수수량 | string | Y | 1 |  |
| TOTAL_ASKP_RSQN | 총매도호가잔량 | string | Y | 1 |  |
| TOTAL_BIDP_RSQN | 총매수호가잔량 | string | Y | 1 |  |
| PRDY_VOL_VRSS_ACML_VOL_RATE | 전일거래량대비등락율 | string | Y | 1 |  |
| DYNM_MXPR | 실시간상한가 | string | Y | 8 |  |
| DYNM_PRC_LIMT_YN | 실시간가격제한구분 | string | Y | 1 |  |
| DYNM_LLAM | 실시간하한가 | string | Y | 8 |  |
| {
    "header": {
        "approval_key": "35xxxxxa-bxxa-4xxb-87xxx-f56xxxxxxxxxx",
        "custtype": "P",
        "tr_type": "1",
        "content-type": "utf-8"
    },
    "body": {
        "input": {
            "tr_id": "H0EUCNT0",
            "tr_key": "301V06362"
        }
    }
} |  |  |  |  |  |
| # 연결 확인
{
    "header": {
        "tr_id": "H0EUCNT0", 
        "tr_key": "301V06362", 
        "encrypt": "N"
        }, 
    "body": {
        "rt_cd": "0", 
        "msg_cd": "OPSP0000",
        "msg1": "SUBSCRIBE SUCCESS", 
        "output": {
            "iv": "0123456789abcdef", 
            "key": "abcdefghijklmnopabcdefghijklmnop"}
        }
}

# output
0|H0EUCNT0|001|301V06362^190612^2.98^5^-0.35^-10.51^3.06^3.09^2.98^1^106^0^-nan^0^0
^000000^5^-0.08^000000^5^-0.11^000000^3^0.00^0.25^0.00^0.00^2.98^-nan^-nan^-nan^nan^-nan^84.55^-nan^0
^-nan^nan^32.50^-nan^-363.10^3.00^2.98^15^1^33^18^-15^80^26^37^27^0.00

# output - 복호화 후
#### 야간옵션(EUREX) 체결 ####
============================================
### [1 / 1]
옵션단축종목코드     [301V06362]
영업시간         [190612]
옵션현재가        [2.98]
전일대비부호       [5]
옵션전일대비       [-0.35]
전일대비율        [-10.51]
옵션시가2        [3.06]
옵션최고가        [3.09]
옵션최저가        [2.98]
최종거래량        [1]
누적거래량        [106]
누적거래대금       [0]
HTS이론가       [-nan]
HTS미결제약정수량   [0]
미결제약정수량증감    [0]
시가시간         [000000]
시가2대비현재가부호   [5]
시가대비지수현재가    [-0.08]
최고가시간        [000000]
최고가대비현재가부호   [5]
최고가대비지수현재가   [-0.11]
최저가시간        [000000]
최저가대비현재가부호   [3]
최저가대비지수현재가   [0.00]
매수2비율        [0.25]
프리미엄값        [0.00]
내재가치값        [0.00]
시간가치값        [2.98]
델타           [-nan]
감마           [-nan]
베가           [-nan]
세타           [nan]
로우           [-nan]
HTS내재변동성     [84.55]
괴리도          [-nan]
미결제약정직전수량증감  [0]
이론베이시스       [-nan]
역사적변동성       [nan]
체결강도         [32.50]
괴리율          [-nan]
시장베이시스       [-363.10]
옵션매도호가1      [3.00]
옵션매수호가1      [2.98]
매도호가잔량1      [15]
매수호가잔량1      [1]
매도체결건수       [33]
매수체결건수       [18]
순매수체결건수      [-15]
총매도수량        [80]
총매수수량        [26]
총매도호가잔량      [37]
총매수호가잔량      [27]
전일거래량대비등락율   [0.00] |  |  |  |  |  |

> 원본 시트명: `KRX야간옵션 실시간체결가`
