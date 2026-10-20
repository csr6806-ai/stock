import os
import re
import pandas as pd

def excel_to_markdown_converter(excel_filename, output_dir="tr_docs"):
    # 실행 파일(스크립트)이 위치한 디렉터리 기준 절대 경로 설정
    current_dir = os.path.dirname(os.path.abspath(__file__)) if '__file__' in locals() else os.getcwd()
    excel_path = os.path.join(current_dir, excel_filename)
    
    # 스크립트가 있는 위치 하위에 tr_docs 폴더 경로 설정
    target_output_dir = os.path.join(current_dir, output_dir)
    os.makedirs(target_output_dir, exist_ok=True)
    
    # 엑셀 파일 로드
    try:
        xls = pd.ExcelFile(excel_path)
    except Exception as e:
        print(f"엑셀 파일을 열 수 없습니다: {e}")
        return

    # 모든 시트 순회
    for sheet_name in xls.sheet_names:
        df = pd.read_excel(xls, sheet_name=sheet_name).fillna("")
        
        # 괄호 안의 문자열 추출 (예: "주문체결(00)" -> "00")
        match = re.search(r'\((.*?)\)', sheet_name)
        if match:
            file_name_core = match.group(1).strip()
        else:
            file_name_core = sheet_name.strip()
            
        # 파일명으로 사용할 수 없는 특수문자 제거
        safe_file_name = re.sub(r'[\\/*?:"<>|]', "", file_name_core)
        if not safe_file_name:
            safe_file_name = "sheet"
            
        output_file_path = os.path.join(target_output_dir, f"{safe_file_name}.md")
        
        # tabulate 없이 직접 마크다운 테이블 문자열 생성 (수동 변환)
        columns = [str(col) for col in df.columns]
        header_line = "| " + " | ".join(columns) + " |"
        separator_line = "| " + " | ".join(["---"] * len(columns)) + " |"
        
        row_lines = []
        for _, row in df.iterrows():
            row_str = " | ".join([str(val) for val in row.values])
            row_lines.append(f"| {row_str} |")
            
        markdown_table = "\n".join([header_line, separator_line] + row_lines)
        markdown_content = f"# 시트 원본 이름: {sheet_name}\n\n{markdown_table}\n"
        
        with open(output_file_path, "w", encoding="utf-8") as f:
            f.write(markdown_content)
            
        print(f"저장 완료: {output_file_path} (시트: {sheet_name})")

if __name__ == "__main__":
    target_excel = "키움 REST API 문서.xlsx"
    excel_to_markdown_converter(target_excel)