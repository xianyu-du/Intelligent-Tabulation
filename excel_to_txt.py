import pandas as pd

def excel_to_txt(excel_path, txt_path):
    # 读取Excel文件
    df = pd.read_excel(excel_path)
    # 将DataFrame写入txt文件
    with open(txt_path, 'w', encoding='utf-8') as f:
        f.write(df.to_string(index=False))

if __name__ == "__main__":
    excel_path = "空白日作业计划2026.04.23.xlsx"
    txt_path = "output.txt"
    excel_to_txt(excel_path, txt_path)
    print(f"已将 {excel_path} 的内容输出到 {txt_path}")
