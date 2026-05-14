
import sys
import os
import json
import requests
import re
from copy import copy
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QLineEdit,
    QTextEdit, QFileDialog, QProgressBar, QMessageBox
)
from PySide6.QtCore import Qt, QThread, Signal
from openpyxl import load_workbook
import config


class FillWorker(QThread):
    log = Signal(str)
    status = Signal(str)
    progress = Signal(int)
    done = Signal(bool, str, object)

    def __init__(self, app_ref, excel_path, content, out_path):
        super().__init__()
        self.app_ref = app_ref
        self.excel_path = excel_path
        self.content = content
        self.out_path = out_path

    def run(self):
        try:
            self.status.emit("状态: 正在解析Excel模板结构...")
            self.progress.emit(10)
            template_info = self.app_ref.extract_excel_template_info(self.excel_path)
            if not template_info:
                self.done.emit(False, "无法识别Excel表头，请检查模板格式", None)
                return
            self.log.emit(f"[日志] 识别到表头行: {template_info.get('header_row')}")
            self.log.emit(f"[日志] 识别到表头字段: {template_info.get('headers')}")

            self.status.emit("状态: 正在调用大模型生成JSON...")
            self.progress.emit(35)
            json_data = self.app_ref.call_llm_api(self.content, template_info, self.log.emit)
            if not json_data:
                self.done.emit(False, "大模型生成失败，请查看日志", None)
                return

            self.log.emit("[日志] 大模型返回JSON如下：")
            self.log.emit(json.dumps(json_data, ensure_ascii=False, indent=2))

            self.status.emit("状态: 正在回填Excel...")
            self.progress.emit(75)
            written = self.app_ref.fill_excel_with_json(
                self.excel_path,
                self.out_path,
                json_data,
                template_info,
                self.log.emit
            )
            self.log.emit(f"[日志] 共回填 {written} 行数据")
            self.progress.emit(100)
            self.done.emit(True, f"已导出到: {self.out_path}", json_data)
        except Exception as e:
            self.log.emit(f"[日志] 后台任务异常: {e}")
            self.done.emit(False, f"处理失败: {e}", None)


class ExcelAutoFillApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Excel自动填表助手（简洁版）")
        self.resize(800, 600)
        self.excel_path = None
        self.input_text = ""
        self.json_data = None
        self.worker = None
        self.log_file_path = os.path.join(os.path.dirname(__file__), "excelapp.log")
        self.init_ui()

    def init_ui(self):
        main = QWidget()
        layout = QVBoxLayout(main)

        # Excel选择
        file_layout = QHBoxLayout()
        self.excel_input = QLineEdit(); self.excel_input.setPlaceholderText("选择要填的Excel模板")
        self.excel_input.setReadOnly(True)
        file_layout.addWidget(self.excel_input)
        self.excel_btn = QPushButton("选择Excel")
        self.excel_btn.clicked.connect(self.pick_excel)
        file_layout.addWidget(self.excel_btn)
        layout.addLayout(file_layout)

        # 填写/粘贴内容
        self.text_input = QTextEdit(); self.text_input.setPlaceholderText("请粘贴领导发来的填表内容或上传txt/word")
        layout.addWidget(self.text_input)

        # 上传txt/word
        word_layout = QHBoxLayout()
        self.word_btn = QPushButton("上传TXT/Word")
        self.word_btn.clicked.connect(self.pick_word_txt)
        word_layout.addWidget(self.word_btn)
        self.status = QLabel("状态: 就绪")
        word_layout.addWidget(self.status)
        layout.addLayout(word_layout)

        # 生成JSON并回填
        btn_layout = QHBoxLayout()
        self.analyze_btn = QPushButton("一键生成填表JSON并回填Excel")
        self.analyze_btn.clicked.connect(self.analyze_and_fill)
        btn_layout.addWidget(self.analyze_btn)
        self.progress = QProgressBar(); self.progress.setValue(0)
        btn_layout.addWidget(self.progress)
        layout.addLayout(btn_layout)

        # JSON展示
        self.json_output = QTextEdit()
        self.json_output.setReadOnly(True)
        self.json_output.setPlaceholderText("生成的填表JSON将在此显示")
        layout.addWidget(self.json_output)

        self.setCentralWidget(main)

    def _log(self, text):
        self.json_output.append(text)
        self.json_output.ensureCursorVisible()
        try:
            with open(self.log_file_path, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except Exception:
            pass


    def pick_excel(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择Excel模板", "", "Excel Files (*.xlsx *.xls)")
        if path:
            self.excel_input.setText(path)
            self.excel_path = path
            self.status.setText(f"已选择Excel: {os.path.basename(path)}")

    def pick_word_txt(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择Word或TXT文件", "", "Word/TXT Files (*.docx *.txt)")
        if path:
            if path.endswith('.txt'):
                with open(path, 'r', encoding='utf-8') as f:
                    self.text_input.setText(f.read())
            elif path.endswith('.docx'):
                try:
                    import docx
                    doc = docx.Document(path)
                    text = '\n'.join([p.text for p in doc.paragraphs])
                    self.text_input.setText(text)
                except Exception as e:
                    QMessageBox.warning(self, "错误", f"读取Word失败: {e}")
            self.status.setText(f"已选择: {os.path.basename(path)}")


    def analyze_and_fill(self):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "提示", "任务正在执行中，请稍候")
            return

        content = self.text_input.toPlainText().strip()
        if not self.excel_path:
            QMessageBox.warning(self, "提示", "请先选择Excel模板！")
            return
        if not content:
            QMessageBox.warning(self, "提示", "请先输入或上传要分析的内容！")
            return

        out_path, _ = QFileDialog.getSaveFileName(self, "导出填好数据的Excel", "", "Excel Files (*.xlsx)")
        if not out_path:
            return

        self.progress.setValue(0)
        self.status.setText("状态: 已启动后台任务")
        self.analyze_btn.setEnabled(False)
        self._log("\n---\n[日志] 开始后台处理任务")

        self.worker = FillWorker(self, self.excel_path, content, out_path)
        self.worker.log.connect(self._log)
        self.worker.status.connect(self.status.setText)
        self.worker.progress.connect(self.progress.setValue)
        self.worker.done.connect(self.on_worker_done)
        self.worker.start()

    def on_worker_done(self, ok, message, json_data):
        self.analyze_btn.setEnabled(True)
        if ok:
            self.json_data = json_data
            self.status.setText(message)
            QMessageBox.information(self, "导出成功", message)
        else:
            self.status.setText("状态: 处理失败")
            QMessageBox.warning(self, "失败", message)

    def call_llm_api(self, content, template_info, log_cb=None):
        """
        调用大模型API，强制返回JSON结构。
        """
        try:
            api_key = getattr(config, 'API_KEY', None)
            base_url = getattr(config, 'BASE_URL', None)
            model_name = getattr(config, 'MODEL_NAME', None)
            if not api_key or not base_url or not model_name:
                if log_cb:
                    log_cb("[日志] API配置缺失，请检查config.py")
                raise RuntimeError("API配置缺失，请检查config.py")

            dedup_user_text = self.dedup_text_lines(content)
            header_list = template_info.get("headers", [])

            # 强约束：只允许输出JSON，不允许Markdown
            system_prompt = (
                "你是一个结构化信息提取助手。"
                "必须且只能输出合法JSON，不允许输出任何解释、注释、代码块标记。"
                "输出格式固定为："
                "{\"rows\":[{...}]}。"
                "其中每个对象的key必须来自提供的表头列表，不能新增key。"
                "没有信息的字段填空字符串。"
            )
            user_prompt = (
                "请基于以下Excel模板信息和用户文本，提取可回填数据。\n\n"
                f"Excel表头字段（去重后）:\n{json.dumps(header_list, ensure_ascii=False)}\n\n"
                "输出JSON要求:\n"
                "1) 顶层必须是对象，且仅包含一个字段 rows\n"
                "2) rows 是数组，每个元素是一行数据对象\n"
                "3) 每个数据对象只允许使用表头字段作为key\n"
                "4) 严禁输出Markdown或解释文字\n\n"
                f"用户文本（去重后）:\n{dedup_user_text}"
            )

            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            }
            payload = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt}
                ],
                "temperature": 0.1
            }

            if log_cb:
                log_cb(f"[日志] 请求URL: {base_url}")
                log_cb(f"[日志] 模型: {model_name}")
                log_cb(f"[日志] 识别到表头数: {len(header_list)}")
                log_cb(f"[日志] 请求Header: {headers}")
                log_cb(f"[日志] 请求Payload: {json.dumps(payload, ensure_ascii=False)}")

            resp = requests.post(base_url, headers=headers, json=payload, timeout=180)
            if log_cb:
                log_cb(f"[日志] 响应状态码: {resp.status_code}")
                log_cb(f"[日志] 响应内容: {resp.text}")
            if resp.status_code == 200:
                data = resp.json()
                # 兼容OpenAI风格/其他兼容风格
                if 'choices' in data and data['choices']:
                    content_text = data['choices'][0].get('message', {}).get('content', '')
                elif 'result' in data:
                    content_text = data['result']
                else:
                    content_text = data.get('content', '')

                parsed = self.parse_ai_json(content_text)
                if not parsed:
                    if log_cb:
                        log_cb("[日志] AI返回内容不是合法JSON")
                    return None

                rows = parsed.get("rows")
                if not isinstance(rows, list):
                    if log_cb:
                        log_cb("[日志] JSON缺少rows数组")
                    return None

                # 只保留表头字段，防止AI新增字段破坏回填
                cleaned_rows = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    cleaned = {k: self.to_text(row.get(k, "")) for k in header_list}
                    if any(v.strip() for v in cleaned.values()):
                        cleaned_rows.append(cleaned)
                return {"rows": cleaned_rows}
            else:
                raise RuntimeError(f"API错误: {resp.status_code}: {resp.text}")
        except Exception as e:
            if log_cb:
                log_cb(f"[日志] 大模型调用失败: {e}")
        return None

    def parse_ai_json(self, content_text):
        if not content_text:
            return None
        try:
            return json.loads(content_text)
        except Exception:
            match = re.search(r'\{[\s\S]*\}', content_text)
            if not match:
                return None
            try:
                return json.loads(match.group())
            except Exception:
                return None

    def to_text(self, value):
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    def dedup_text_lines(self, text):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        seen = set()
        deduped = []
        for line in lines:
            if line not in seen:
                seen.add(line)
                deduped.append(line)
        return "\n".join(deduped)

    def extract_excel_template_info(self, excel_path):
        wb = load_workbook(excel_path)
        ws = wb.active
        header_row = self.find_header_row(ws)
        if not header_row:
            return None

        headers = []
        header_col_map = {}
        for col in range(1, ws.max_column + 1):
            cell_value = ws.cell(row=header_row, column=col).value
            text = self.to_text(cell_value).strip()
            if text and text not in header_col_map:
                header_col_map[text] = col
                headers.append(text)

        return {
            "sheet": ws.title,
            "header_row": header_row,
            "headers": headers,
            "header_col_map": header_col_map
        }

    def find_header_row(self, ws):
        best_row = None
        best_score = 0
        for r in range(1, min(ws.max_row, 80) + 1):
            score = 0
            for c in range(1, ws.max_column + 1):
                value = ws.cell(row=r, column=c).value
                text = self.to_text(value).strip()
                if not text:
                    continue
                if len(text) <= 20 and "\n" not in text:
                    score += 1
            if score > best_score:
                best_score = score
                best_row = r

        if best_score < 3:
            return None
        return best_row

    def fill_excel_with_json(self, in_path, out_path, json_data, template_info, log_cb=None):
        rows = json_data.get("rows", []) if isinstance(json_data, dict) else []
        if not rows:
            raise ValueError("JSON中没有可回填的rows数据")

        wb = load_workbook(in_path)
        ws = wb[template_info["sheet"]]
        header_row = template_info["header_row"]
        header_col_map = template_info["header_col_map"]

        data_cols = sorted(header_col_map.values())
        style_row = header_row + 1
        serial_key = self.find_serial_key(header_col_map)
        next_append_row = header_row + 1
        while self.row_has_data(ws, next_append_row, data_cols):
            next_append_row += 1

        written = 0
        for row_obj in rows:
            target_row = None
            if serial_key:
                serial_num = self.parse_serial_number(row_obj.get(serial_key, ""))
                if serial_num is not None and serial_num > 0:
                    target_row = header_row + serial_num
                    if log_cb:
                        log_cb(f"[日志] 按序号定位: 序号={serial_num} -> 行={target_row}")

            # 没有序号时回退到下一个空行
            if target_row is None:
                target_row = next_append_row
                if log_cb:
                    log_cb(f"[日志] 未识别序号，回退追加到行={target_row}")
                while self.row_has_data(ws, next_append_row, data_cols):
                    next_append_row += 1

            for header, col in header_col_map.items():
                value = self.to_text(row_obj.get(header, ""))
                target_cell = ws.cell(row=target_row, column=col)
                target_cell.value = value
                # 覆盖既有行时保留原样式；新行则复制样式模板
                if not ws.cell(row=target_row, column=col).has_style:
                    self.copy_cell_style(ws, style_row, col, target_row, col)
            written += 1

        wb.save(out_path)
        return written

    def row_has_data(self, ws, row_idx, cols):
        for col in cols:
            value = ws.cell(row=row_idx, column=col).value
            if self.to_text(value).strip():
                return True
        return False

    def find_serial_key(self, header_col_map):
        if "序号" in header_col_map:
            return "序号"
        for key in header_col_map.keys():
            if "序号" in key or "编号" in key:
                return key
        return None

    def parse_serial_number(self, value):
        text = self.to_text(value).strip()
        if not text:
            return None
        match = re.search(r"\d+", text)
        if not match:
            return None
        try:
            return int(match.group())
        except Exception:
            return None

    def copy_cell_style(self, ws, src_row, src_col, dst_row, dst_col):
        src = ws.cell(row=src_row, column=src_col)
        dst = ws.cell(row=dst_row, column=dst_col)
        if src.has_style:
            dst._style = copy(src._style)
        if src.number_format:
            dst.number_format = src.number_format
        if src.font:
            dst.font = copy(src.font)
        if src.fill:
            dst.fill = copy(src.fill)
        if src.border:
            dst.border = copy(src.border)
        if src.alignment:
            dst.alignment = copy(src.alignment)
        if src.protection:
            dst.protection = copy(src.protection)

if __name__ == '__main__':
    app = QApplication(sys.argv)
    window = ExcelAutoFillApp()
    window.show()
    sys.exit(app.exec())
