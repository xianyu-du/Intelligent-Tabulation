import json
import os
import re
from copy import copy
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from openpyxl import load_workbook
from PySide6.QtCore import QDate, QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import config


class BatchWorker(QThread):
    log = Signal(str)
    status = Signal(str)
    progress = Signal(int)
    done = Signal(bool, str)

    def __init__(self, app_ref, excel_path, date_text, text_blocks, multi_blocks, out_path, parallel_enabled):
        super().__init__()
        self.app_ref = app_ref
        self.excel_path = excel_path
        self.date_text = date_text
        self.text_blocks = text_blocks
        self.multi_blocks = multi_blocks
        self.out_path = out_path
        self.parallel_enabled = parallel_enabled

    def run(self):
        try:
            self.status.emit("状态: 解析模板结构...")
            self.progress.emit(5)
            template_info = self.app_ref.extract_excel_template_info(self.excel_path)
            if not template_info:
                self.done.emit(False, "无法识别模板表头，请检查模板文件")
                return

            normalized_date = self.app_ref.normalize_date(self.date_text)
            if not normalized_date:
                self.done.emit(False, "日期格式不正确，请输入如 2026.4.24 或 2026/04/24")
                return

            start_time, end_time = self.app_ref.fixed_start_end_time(normalized_date)
            self.log.emit(f"[日志] 使用日期: {normalized_date}")
            self.log.emit(f"[日志] 固定开工/收工: {start_time} / {end_time}")

            self.status.emit("状态: 调用AI提取字段...")
            self.progress.emit(15)

            all_blocks = list(self.text_blocks)
            if self.multi_blocks:
                self.log.emit(f"[日志] 检测到 {len(self.multi_blocks)} 个多工程文本框，开始逐框拆分...")
                for idx, multi_text in enumerate(self.multi_blocks, start=1):
                    self.log.emit(f"[日志] 拆分多工程文本框 #{idx}")
                    split_blocks = self.app_ref.split_multi_project_text(multi_text, self.log.emit)
                    self.log.emit(f"[日志] 多工程文本框 #{idx} 拆分得到 {len(split_blocks)} 段")
                    all_blocks.extend(split_blocks)

            if not all_blocks:
                self.done.emit(False, "没有可处理的文本块")
                return

            records = self.process_blocks(template_info, normalized_date, start_time, end_time, all_blocks)
            if not records:
                self.done.emit(False, "AI未提取到可回填记录，请检查粘贴内容")
                return

            self.status.emit("状态: 回填Excel并更新汇总...")
            self.progress.emit(80)
            self.app_ref.write_template_excel(
                self.excel_path,
                self.out_path,
                template_info,
                normalized_date,
                records,
                self.log.emit,
            )

            self.progress.emit(100)
            self.done.emit(True, f"导出成功: {self.out_path}")
        except Exception as exc:
            self.log.emit(f"[日志] 后台异常: {exc}")
            self.done.emit(False, f"处理失败: {exc}")

    def process_blocks(self, template_info, normalized_date, start_time, end_time, all_blocks):
        if self.parallel_enabled and len(all_blocks) > 1:
            max_workers = min(4, len(all_blocks))
            self.log.emit(f"[日志] 并行处理开启，worker={max_workers}")
            return self.process_parallel(template_info, normalized_date, start_time, end_time, all_blocks, max_workers)
        self.log.emit("[日志] 串行处理模式")
        return self.process_sequential(template_info, normalized_date, start_time, end_time, all_blocks)

    def process_sequential(self, template_info, normalized_date, start_time, end_time, all_blocks):
        output = []
        total = len(all_blocks)
        for i, text in enumerate(all_blocks, start=1):
            self.log.emit(f"[日志] 处理第 {i}/{total} 段文本")
            rec = self.app_ref.extract_one_record(
                text,
                template_info,
                normalized_date,
                start_time,
                end_time,
                i,
                self.log.emit,
            )
            if rec:
                output.append(rec)
            p = 15 + int((i / total) * 55)
            self.progress.emit(p)
        return output

    def process_parallel(self, template_info, normalized_date, start_time, end_time, all_blocks, max_workers):
        output = [None] * len(all_blocks)
        total = len(all_blocks)
        done_count = 0

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_map = {}
            for idx, text in enumerate(all_blocks):
                future = pool.submit(
                    self.app_ref.extract_one_record,
                    text,
                    template_info,
                    normalized_date,
                    start_time,
                    end_time,
                    idx + 1,
                    None,
                )
                future_map[future] = idx

            for future in as_completed(future_map):
                idx = future_map[future]
                try:
                    rec = future.result()
                    output[idx] = rec
                    self.log.emit(f"[日志] 第 {idx + 1} 段处理完成")
                except Exception as exc:
                    self.log.emit(f"[日志] 第 {idx + 1} 段处理失败: {exc}")
                done_count += 1
                p = 15 + int((done_count / total) * 55)
                self.progress.emit(p)

        return [r for r in output if r]


class DailyPlanExcelApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("日作业计划自动填表")
        self.resize(980, 760)

        self.excel_path = ""
        self.worker = None
        self.selected_date = ""
        self.entry_widgets = []
        self.multi_entry_widgets = []
        self.log_file_path = os.path.join(os.path.dirname(__file__), "excelapp_daily_plan.log")

        self.init_ui()

    def init_ui(self):
        root = QWidget()
        root_layout = QVBoxLayout(root)

        file_line = QHBoxLayout()
        self.excel_input = QLineEdit()
        self.excel_input.setPlaceholderText("选择固定模板Excel（空白日作业计划）")
        self.excel_input.setReadOnly(True)
        file_line.addWidget(self.excel_input)

        pick_btn = QPushButton("选择模板")
        pick_btn.clicked.connect(self.pick_excel)
        file_line.addWidget(pick_btn)
        root_layout.addLayout(file_line)

        date_line = QHBoxLayout()
        date_line.addWidget(QLabel("填写日期（开始时强制选择）"))
        self.date_preview = QLineEdit()
        self.date_preview.setReadOnly(True)
        self.date_preview.setPlaceholderText("点击“开始生成并回填”后将弹出日期选择")
        date_line.addWidget(self.date_preview)

        self.parallel_cb = QCheckBox("并行处理每段文本")
        self.parallel_cb.setChecked(True)
        date_line.addWidget(self.parallel_cb)
        root_layout.addLayout(date_line)

        action_line = QHBoxLayout()
        add_btn = QPushButton("新增粘贴框")
        add_btn.clicked.connect(self.add_entry_box)
        action_line.addWidget(add_btn)

        import_btn = QPushButton("从TXT导入一段")
        import_btn.clicked.connect(self.import_txt_into_box)
        action_line.addWidget(import_btn)

        self.start_btn = QPushButton("开始生成并回填")
        self.start_btn.clicked.connect(self.start_batch)
        action_line.addWidget(self.start_btn)

        action_line.addStretch(1)
        root_layout.addLayout(action_line)

        body_line = QHBoxLayout()

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.entries_host = QWidget()
        self.entries_layout = QVBoxLayout(self.entries_host)
        self.entries_layout.setContentsMargins(0, 0, 0, 0)
        self.entries_layout.setSpacing(8)
        self.scroll.setWidget(self.entries_host)
        body_line.addWidget(self.scroll, 2)

        multi_frame = QFrame()
        multi_frame.setFrameShape(QFrame.StyledPanel)
        multi_layout = QVBoxLayout(multi_frame)
        multi_layout.addWidget(QLabel("多工程文本粘贴框（支持多个，单段中包含多个工程时使用）"))

        multi_action = QHBoxLayout()
        add_multi_btn = QPushButton("新增多工程框")
        add_multi_btn.clicked.connect(self.add_multi_entry_box)
        multi_action.addWidget(add_multi_btn)

        import_multi_btn = QPushButton("从TXT导入到多工程框")
        import_multi_btn.clicked.connect(self.import_txt_into_multi_box)
        multi_action.addWidget(import_multi_btn)
        multi_action.addStretch(1)
        multi_layout.addLayout(multi_action)

        self.multi_scroll = QScrollArea()
        self.multi_scroll.setWidgetResizable(True)
        self.multi_host = QWidget()
        self.multi_entries_layout = QVBoxLayout(self.multi_host)
        self.multi_entries_layout.setContentsMargins(0, 0, 0, 0)
        self.multi_entries_layout.setSpacing(8)
        self.multi_scroll.setWidget(self.multi_host)
        multi_layout.addWidget(self.multi_scroll)

        self.add_multi_entry_box()
        body_line.addWidget(multi_frame, 1)

        root_layout.addLayout(body_line)

        self.add_entry_box()

        self.progress = QProgressBar()
        self.progress.setValue(0)
        root_layout.addWidget(self.progress)

        self.status = QLabel("状态: 就绪")
        root_layout.addWidget(self.status)

        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setPlaceholderText("运行日志")
        root_layout.addWidget(self.log_box)

        self.setCentralWidget(root)

    def _log(self, text):
        self.log_box.append(text)
        self.log_box.ensureCursorVisible()
        try:
            with open(self.log_file_path, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except Exception:
            pass

    def pick_excel(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择Excel模板", "", "Excel Files (*.xlsx *.xls)")
        if path:
            self.excel_path = path
            self.excel_input.setText(path)
            self.status.setText("状态: 已选择模板")

    def add_entry_box(self, preset_text=""):
        frame = QFrame()
        frame.setFrameShape(QFrame.StyledPanel)
        lay = QVBoxLayout(frame)

        header = QHBoxLayout()
        title = QLabel(f"文本块 #{len(self.entry_widgets) + 1}")
        header.addWidget(title)

        del_btn = QPushButton("删除")
        header.addWidget(del_btn)
        header.addStretch(1)
        lay.addLayout(header)

        txt = QTextEdit()
        txt.setPlaceholderText("粘贴一段微信记录（一个工程一段）")
        txt.setMinimumHeight(130)
        if preset_text:
            txt.setText(preset_text)
        lay.addWidget(txt)

        self.entries_layout.addWidget(frame)
        self.entry_widgets.append((frame, title, txt))

        del_btn.clicked.connect(lambda: self.remove_entry_box(frame))
        self.refresh_box_titles()

    def remove_entry_box(self, frame):
        if len(self.entry_widgets) <= 1:
            QMessageBox.information(self, "提示", "至少保留一个粘贴框")
            return
        for i, (f, _t, _txt) in enumerate(self.entry_widgets):
            if f is frame:
                self.entry_widgets.pop(i)
                f.setParent(None)
                f.deleteLater()
                break
        self.refresh_box_titles()

    def refresh_box_titles(self):
        for i, (_frame, title, _txt) in enumerate(self.entry_widgets, start=1):
            title.setText(f"文本块 #{i}")

    def import_txt_into_box(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择TXT文件", "", "Text Files (*.txt)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
            self.add_entry_box(text)
        except Exception as exc:
            QMessageBox.warning(self, "错误", f"读取TXT失败: {exc}")

    def add_multi_entry_box(self, preset_text=""):
        frame = QFrame()
        frame.setFrameShape(QFrame.StyledPanel)
        lay = QVBoxLayout(frame)

        header = QHBoxLayout()
        title = QLabel(f"多工程文本块 #{len(self.multi_entry_widgets) + 1}")
        header.addWidget(title)

        del_btn = QPushButton("删除")
        header.addWidget(del_btn)
        header.addStretch(1)
        lay.addLayout(header)

        txt = QTextEdit()
        txt.setPlaceholderText(
            "粘贴一段包含多个工程/多个作业点的微信文本。\n"
            "程序会先AI拆分，再逐条提取。"
        )
        txt.setMinimumHeight(130)
        if preset_text:
            txt.setText(preset_text)
        lay.addWidget(txt)

        self.multi_entries_layout.addWidget(frame)
        self.multi_entry_widgets.append((frame, title, txt))

        del_btn.clicked.connect(lambda: self.remove_multi_entry_box(frame))
        self.refresh_multi_box_titles()

    def remove_multi_entry_box(self, frame):
        if len(self.multi_entry_widgets) <= 1:
            QMessageBox.information(self, "提示", "至少保留一个多工程文本框")
            return
        for i, (f, _t, _txt) in enumerate(self.multi_entry_widgets):
            if f is frame:
                self.multi_entry_widgets.pop(i)
                f.setParent(None)
                f.deleteLater()
                break
        self.refresh_multi_box_titles()

    def refresh_multi_box_titles(self):
        for i, (_frame, title, _txt) in enumerate(self.multi_entry_widgets, start=1):
            title.setText(f"多工程文本块 #{i}")

    def import_txt_into_multi_box(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择TXT文件", "", "Text Files (*.txt)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
            self.add_multi_entry_box(text)
        except Exception as exc:
            QMessageBox.warning(self, "错误", f"读取TXT失败: {exc}")

    def collect_text_blocks(self):
        blocks = []
        for _frame, _title, txt in self.entry_widgets:
            content = txt.toPlainText().strip()
            if content:
                blocks.append(content)
        return blocks

    def collect_multi_text_blocks(self):
        blocks = []
        for _frame, _title, txt in self.multi_entry_widgets:
            content = txt.toPlainText().strip()
            if content:
                blocks.append(content)
        return blocks

    def start_batch(self):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "提示", "任务正在执行中")
            return

        if not self.excel_path:
            QMessageBox.warning(self, "提示", "请先选择模板Excel")
            return

        blocks = self.collect_text_blocks()
        multi_blocks = self.collect_multi_text_blocks()
        if not blocks and not multi_blocks:
            QMessageBox.warning(self, "提示", "请至少填写一个单工程或多工程文本块")
            return

        chosen_date = self.choose_date_dialog()
        if not chosen_date:
            QMessageBox.warning(self, "提示", "必须选择填写日期后才能开始")
            return
        self.selected_date = chosen_date
        self.date_preview.setText(chosen_date)
        self._log(f"[日志] 已选择填写日期: {chosen_date}")

        out_path, _ = QFileDialog.getSaveFileName(self, "导出结果", "", "Excel Files (*.xlsx)")
        if not out_path:
            return

        self.log_box.clear()
        self.progress.setValue(0)
        self.start_btn.setEnabled(False)
        self.status.setText("状态: 后台处理中")

        self.worker = BatchWorker(
            self,
            self.excel_path,
            self.selected_date,
            blocks,
            multi_blocks,
            out_path,
            self.parallel_cb.isChecked(),
        )
        self.worker.log.connect(self._log)
        self.worker.status.connect(self.status.setText)
        self.worker.progress.connect(self.progress.setValue)
        self.worker.done.connect(self.on_done)
        self.worker.start()

    def on_done(self, ok, message):
        self.start_btn.setEnabled(True)
        if ok:
            self.status.setText("状态: 完成")
            QMessageBox.information(self, "完成", message)
        else:
            self.status.setText("状态: 失败")
            QMessageBox.warning(self, "失败", message)

    def normalize_date(self, text):
        text = (text or "").strip()
        if not text:
            return None
        text = text.replace("年", "/").replace("月", "/").replace("日", "")
        text = text.replace(".", "/").replace("-", "/")
        m = re.match(r"^(\d{4})/(\d{1,2})/(\d{1,2})$", text)
        if not m:
            return None
        y, mo, d = m.groups()
        return f"{int(y):04d}/{int(mo):02d}/{int(d):02d}"

    def choose_date_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("请选择填写日期")
        dialog.resize(320, 120)

        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("请选择本次作业计划日期（必填）"))

        date_edit = QDateEdit()
        date_edit.setCalendarPopup(True)
        date_edit.setDisplayFormat("yyyy/MM/dd")
        date_edit.setDate(QDate.currentDate())
        layout.addWidget(date_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        if dialog.exec() != QDialog.Accepted:
            return ""
        return date_edit.date().toString("yyyy/MM/dd")

    def fixed_start_end_time(self, date_yyyymmdd):
        start = f"{date_yyyymmdd}\n 07:00:00"
        end = f"{date_yyyymmdd}\n20:00:00"
        return start, end

    def parse_ai_json(self, content_text):
        if not content_text:
            return None
        try:
            return json.loads(content_text)
        except Exception:
            match = re.search(r"\{[\s\S]*\}", content_text)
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
        lines = [x.strip() for x in text.splitlines() if x.strip()]
        seen = set()
        out = []
        for line in lines:
            if line not in seen:
                seen.add(line)
                out.append(line)
        return "\n".join(out)

    def split_multi_project_text(self, text, log_cb=None):
        """将包含多个工程的一段文本拆分成多个工程段落。"""
        text = self.dedup_text_lines(text)
        if not text.strip():
            return []

        api_key = getattr(config, "API_KEY", None)
        base_url = getattr(config, "BASE_URL", None)
        model_name = getattr(config, "MODEL_NAME", None)
        if not api_key or not base_url or not model_name:
            return self.fallback_split_multi_text(text)

        system_prompt = (
            "你是文本拆分助手。"
            "输入是一段包含多个工程作业计划的聊天文本。"
            "请按工程维度拆分，输出合法JSON，不允许解释。"
            "固定输出格式: {\"projects\":[{\"project_name\":\"...\",\"content\":\"...\"}]}。"
            "每个content必须是可直接用于后续字段提取的一段完整工程文本。"
            "工程名称优先从“明日计划”段落中的真实工程名提取。"
            "若同时出现上级标题工程名（如：工程名称:成都杨溪湖220kV线路工程（线路部分））和明日计划中的具体工程名（如：普安—杨溪湖220kV线路工程），必须选择具体工程名。"
            "不要输出空项目，projects数组里每个content必须非空。"
        )
        user_prompt = (
            "请拆分以下多工程文本。\n"
            "若文本内有(1)(2)(3)(4)等多条不同工作点位，也要拆分为独立工程段。\n"
            "注意：如果只有4条明日计划工作，就只输出4个项目，不要凭空补第5个。\n"
            f"原文如下:\n{text}"
        )

        req_headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        req = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
        }

        try:
            if log_cb:
                log_cb("[日志] 多工程拆分AI请求已发送")
            resp = requests.post(base_url, headers=req_headers, json=req, timeout=180)
            if resp.status_code != 200:
                if log_cb:
                    log_cb(f"[日志] 多工程拆分AI失败: {resp.status_code}")
                return self.fallback_split_multi_text(text)

            body = resp.json()
            if "choices" in body and body["choices"]:
                content_text = body["choices"][0].get("message", {}).get("content", "")
            elif "result" in body:
                content_text = body.get("result", "")
            else:
                content_text = body.get("content", "")

            parsed = self.parse_ai_json(content_text)
            if not parsed:
                return self.fallback_split_multi_text(text)

            projects = parsed.get("projects", [])
            out = []
            for item in projects:
                if not isinstance(item, dict):
                    continue
                content = self.to_text(item.get("content", "")).strip()
                if content:
                    out.append(content)
            if out:
                return out
            return self.fallback_split_multi_text(text)
        except Exception as exc:
            if log_cb:
                log_cb(f"[日志] 多工程拆分异常: {exc}")
            return self.fallback_split_multi_text(text)

    def fallback_split_multi_text(self, text):
        """AI拆分失败时的兜底：按中文序号段尝试拆分。"""
        parts = re.split(r"(?=\n?（\d+）)", text)
        cleaned = [p.strip() for p in parts if p.strip()]
        if len(cleaned) <= 1:
            return [text]
        return cleaned

    def extract_one_record(self, text, template_info, normalized_date, start_time, end_time, serial_no, log_cb):
        api_key = getattr(config, "API_KEY", None)
        base_url = getattr(config, "BASE_URL", None)
        model_name = getattr(config, "MODEL_NAME", None)
        if not api_key or not base_url or not model_name:
            raise RuntimeError("config.py 缺少 API 配置")

        headers = template_info.get("headers", [])
        payload = self.build_single_payload(
            self.dedup_text_lines(text),
            headers,
            normalized_date,
            start_time,
            end_time,
            serial_no,
        )

        if log_cb:
            log_cb(f"[日志] 第{serial_no}段 请求URL: {base_url}")
            log_cb(f"[日志] 第{serial_no}段 请求模型: {model_name}")

        req_headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        req = {
            "model": model_name,
            "messages": payload,
            "temperature": 0.1,
        }
        resp = requests.post(base_url, headers=req_headers, json=req, timeout=180)
        if resp.status_code != 200:
            raise RuntimeError(f"第{serial_no}段 API错误 {resp.status_code}: {resp.text}")

        body = resp.json()
        if "choices" in body and body["choices"]:
            content_text = body["choices"][0].get("message", {}).get("content", "")
        elif "result" in body:
            content_text = body.get("result", "")
        else:
            content_text = body.get("content", "")

        parsed = self.parse_ai_json(content_text)
        if not parsed:
            raise RuntimeError(f"第{serial_no}段 AI返回非JSON: {content_text}")

        record = self.clean_record(
            parsed,
            headers,
            normalized_date,
            start_time,
            end_time,
            serial_no,
            log_cb,
        )
        work_text = self.to_text(record.get("今日作业内容", "")).strip()
        if not work_text:
            if log_cb:
                log_cb(f"[日志] 第{serial_no}段 今日作业内容为空，跳过输出")
            return None
        return record

    def build_single_payload(self, user_text, header_list, normalized_date, start_time, end_time, serial_no):
        system_prompt = (
            "你是电力工程日作业计划表的结构化提取助手。"
            "必须仅输出一个合法JSON对象，不允许任何解释或Markdown。"
            "JSON中只允许包含以下字段："
            "序号,工程名称,今日作业内容,计划开工时间,计划收工时间,风险等级,作业风险点,预控措施,工作负责人,到岗到位人员,自有人员,分包人员,分包单位,部门。"
            "其中今日作业内容必须取用户输入中的明日计划工作，并且要完整保留明日计划中的所有编号条目。"
            "严禁忽略前置通用项，例如“1、安全文明施工；2、现场基础设施建设施工；”。"
            "如果明日计划工作存在1、2、3、4...多条，必须全部按原顺序合并到今日作业内容。"
            "今日作业内容中禁止保留条目前缀编号，如（1）、1、2、3等；请仅保留作业事项文本本体。"
            "字段边界必须严格执行：风险等级、工作负责人、工作监护人、监理人员、自有人员、分包人员等信息不能写入今日作业内容。"
            "若原文某条内含“风险等级：三级/四级”等描述，必须从今日作业内容中剥离，并写入风险等级字段。"
            "工程名称提取规则：优先使用明日计划中对应作业条目所属工程名；若存在总标题工程名与明日计划工程名冲突，必须使用明日计划工程名。"
            "计划开工时间和计划收工时间必须使用用户给定固定值。"
            "分包单位为空字符串。"
            "预控措施必须给至少5条，以\n换行，编号1、2、3...。"
            "正例：今日作业内容='（1）N35-N48区段导线展放、拉线地锚设置；（2）N28-N29-N30跨越拆网'，风险等级='三'。"
            "反例：今日作业内容='（1）N35-N48区段导线展放，风险等级：三级，工作负责人：郑华伟'。"
        )

        user_prompt = (
            f"模板表头字段: {json.dumps(header_list, ensure_ascii=False)}\n"
            f"固定日期: {normalized_date}\n"
            f"固定计划开工时间: {start_time}\n"
            f"固定计划收工时间: {end_time}\n"
            f"固定序号: {serial_no}\n"
            "请提取该段文本的一条记录，输出一个JSON对象。\n"
            "重点规则: 今日作业内容=明日计划工作全量条目，不得遗漏任何一条编号内容。\n"
            "重点规则: 输出时去掉今日作业内容里的编号前缀（例如（1）、1、2等），只保留事项本体。\n"
            "重点规则: 今日作业内容只保留作业动作本身，不包含“风险等级/负责人/人数/监理人员”等字段信息。\n"
            "请先识别并剥离每条中的“风险等级：X级”，统一写入风险等级字段；今日作业内容中不得再出现“风险等级”字样。\n"
            "重点规则: 若该条提取后今日作业内容为空，则不要生成该条记录。\n"
            "风险等级仅返回 三 或 四（从用户文本最高风险等级推断）。\n"
            "自有人员=公司人数，分包人员=分包管理人员+工作人员（若有）。\n"
            "文本如下:\n"
            f"{user_text}"
        )

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    def clean_record(self, raw_obj, header_list, normalized_date, start_time, end_time, serial_no, log_cb):
        rec = {k: "" for k in header_list}
        for k in rec.keys():
            rec[k] = self.to_text(raw_obj.get(k, "")).strip()

        if "序号" in rec:
            rec["序号"] = str(serial_no)
        if "计划开工时间" in rec:
            rec["计划开工时间"] = start_time
        if "计划收工时间" in rec:
            rec["计划收工时间"] = end_time
        if "分包单位" in rec:
            rec["分包单位"] = ""

        if "风险等级" in rec:
            rec["风险等级"] = self.normalize_risk_level(rec["风险等级"])

        if "预控措施" in rec:
            rec["预控措施"] = self.ensure_five_measures(
                rec.get("预控措施", ""),
                rec.get("工程名称", ""),
                rec.get("今日作业内容", ""),
                rec.get("作业风险点", ""),
                log_cb,
            )

        return rec

    def normalize_risk_level(self, txt):
        text = self.to_text(txt)
        if "四" in text or "4" in text:
            return "四"
        return "三"

    def ensure_five_measures(self, measures_text, project_name, work_content, risk_points, log_cb):
        lines = self.normalize_measures_lines(measures_text)
        if len(lines) >= 5:
            return self.format_measures_lines(lines)

        if log_cb:
            log_cb("[日志] 预控措施不足5条，尝试二次调用AI补全")
        ai_lines = self.generate_measures_by_ai(project_name, work_content, risk_points, measures_text, log_cb)
        if ai_lines:
            return self.format_measures_lines(ai_lines)

        # 不再使用写死模板，仅保留AI已有内容并规范编号
        if log_cb:
            log_cb("[日志] AI补全预控措施失败，保留原AI输出")
        return self.format_measures_lines(lines)

    def normalize_measures_lines(self, measures_text):
        lines = []
        for line in self.to_text(measures_text).splitlines():
            text = line.strip()
            if not text:
                continue
            text = re.sub(r"^\d+[、.\s]*", "", text)
            lines.append(text)
        return lines

    def format_measures_lines(self, lines):
        out = []
        for i, line in enumerate(lines, start=1):
            out.append(f"{i}、{line}")
        return "\n".join(out)

    def generate_measures_by_ai(self, project_name, work_content, risk_points, existing_text, log_cb):
        api_key = getattr(config, "API_KEY", None)
        base_url = getattr(config, "BASE_URL", None)
        model_name = getattr(config, "MODEL_NAME", None)
        if not api_key or not base_url or not model_name:
            return []

        system_prompt = (
            "你是电力施工安全专家。"
            "请根据工程名称、作业内容、风险点生成预控措施。"
            "必须输出合法JSON，不允许解释文字。"
            "格式固定为: {\"measures\":[\"...\",\"...\",\"...\",\"...\",\"...\"]}。"
            "至少5条，每条一句话，具体且可执行。"
        )
        user_prompt = (
            f"工程名称: {self.to_text(project_name)}\n"
            f"作业内容: {self.to_text(work_content)}\n"
            f"风险点: {self.to_text(risk_points)}\n"
            f"已有措施: {self.to_text(existing_text)}"
        )

        req = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        try:
            resp = requests.post(base_url, headers=headers, json=req, timeout=180)
            if resp.status_code != 200:
                if log_cb:
                    log_cb(f"[日志] 预控措施二次AI调用失败: {resp.status_code}")
                return []

            body = resp.json()
            if "choices" in body and body["choices"]:
                content_text = body["choices"][0].get("message", {}).get("content", "")
            elif "result" in body:
                content_text = body.get("result", "")
            else:
                content_text = body.get("content", "")

            parsed = self.parse_ai_json(content_text)
            if not parsed:
                if log_cb:
                    log_cb("[日志] 预控措施二次AI返回非JSON")
                return []

            measures = parsed.get("measures", [])
            if not isinstance(measures, list):
                return []

            lines = []
            for item in measures:
                text = self.to_text(item).strip()
                text = re.sub(r"^\d+[、.\s]*", "", text)
                if text:
                    lines.append(text)
            return lines[:8]
        except Exception as exc:
            if log_cb:
                log_cb(f"[日志] 预控措施二次AI异常: {exc}")
            return []

    def extract_excel_template_info(self, excel_path):
        wb = load_workbook(excel_path)
        ws = wb.active
        header_row = self.find_header_row(ws)
        if not header_row:
            return None

        headers = []
        header_col_map = {}
        for col in range(1, ws.max_column + 1):
            text = self.to_text(ws.cell(row=header_row, column=col).value).strip()
            if text and text not in header_col_map:
                headers.append(text)
                header_col_map[text] = col

        return {
            "sheet": ws.title,
            "header_row": header_row,
            "headers": headers,
            "header_col_map": header_col_map,
        }

    def find_header_row(self, ws):
        best_row = None
        best_score = 0
        for r in range(1, min(ws.max_row, 80) + 1):
            score = 0
            for c in range(1, ws.max_column + 1):
                txt = self.to_text(ws.cell(row=r, column=c).value).strip()
                if txt and len(txt) <= 20 and "\n" not in txt:
                    score += 1
            if score > best_score:
                best_score = score
                best_row = r
        if best_score < 3:
            return None
        return best_row

    def write_template_excel(self, in_path, out_path, template_info, normalized_date, records, log_cb):
        wb = load_workbook(in_path)
        ws = wb[template_info["sheet"]]
        header_row = template_info["header_row"]
        header_map = template_info["header_col_map"]

        # 更新标题和汇总
        self.update_title(ws, normalized_date)
        self.update_summary(ws, records)

        style_row = header_row + 1
        for rec in records:
            serial = self.parse_serial(rec.get("序号", ""))
            if serial is None or serial <= 0:
                continue
            target_row = header_row + serial
            if log_cb:
                log_cb(f"[日志] 回填 序号={serial} 到行={target_row}")
            for h, col in header_map.items():
                value = self.to_text(rec.get(h, ""))
                cell = ws.cell(row=target_row, column=col)
                cell.value = value
                if not cell.has_style:
                    self.copy_cell_style(ws, style_row, col, target_row, col)

        wb.save(out_path)

    def parse_serial(self, value):
        txt = self.to_text(value)
        m = re.search(r"\d+", txt)
        if not m:
            return None
        return int(m.group())

    def update_title(self, ws, normalized_date):
        date_obj = datetime.strptime(normalized_date, "%Y/%m/%d")
        title = f"锦隆鑫公司{date_obj.strftime('%Y年%m月%d日')}作业计划表"
        ws.cell(row=1, column=1).value = title

    def update_summary(self, ws, records):
        total = len(records)
        risk3 = sum(1 for r in records if self.normalize_risk_level(r.get("风险等级", "")) == "三")
        risk4 = total - risk3

        project_set = set()
        company_total = 0
        subcontract_total = 0
        on_site_people = set()

        for r in records:
            project = self.to_text(r.get("工程名称", "")).strip()
            if project:
                project_set.add(project)

            company_total += self.safe_int(r.get("自有人员", "0"))
            subcontract_total += self.safe_int(r.get("分包人员", "0"))

            raw = self.to_text(r.get("到岗到位人员", ""))
            for name in re.split(r"[、,，/\s]+", raw):
                name = name.strip()
                if name and not re.search(r"^1\d{10}$", name):
                    on_site_people.add(name)

        onsite_count = len(on_site_people)
        projects = len(project_set)

        summary = (
            f"今日作业计划共计{total}项（线路{total}项、变电0项），"
            f"三级作业风险{risk3}项（线路{risk3}项、变电0项），"
            f"四级作业风险{risk4}项（线路{risk4}项、变电0项），"
            f"涉及工程项目{projects}个（线路{projects}个、变电0个），"
            f"公司自有人员{company_total}人（线路{company_total}人、变电0人），"
            f"分包人员{subcontract_total}人（线路{subcontract_total}人、变电0人），"
            f"到岗到位{onsite_count}人（线路{onsite_count}人、变电0人）"
        )
        ws.cell(row=2, column=1).value = summary

    def safe_int(self, value):
        txt = self.to_text(value)
        m = re.search(r"\d+", txt)
        if not m:
            return 0
        return int(m.group())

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


if __name__ == "__main__":
    import sys

    app = QApplication(sys.argv)
    win = DailyPlanExcelApp()
    win.show()
    sys.exit(app.exec())
