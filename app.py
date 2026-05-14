import sys
import os
import json
import shutil
import traceback
from datetime import datetime
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QListWidget, QPushButton, QLabel, QProgressBar, QFileDialog, QTextEdit,
    QLineEdit, QMessageBox, QTabWidget, QTreeWidget, QTreeWidgetItem, QCheckBox,
    QScrollArea, QFrame, QGridLayout, QPlainTextEdit, QDialog, QTableWidget,
    QListWidgetItem,
    QTableWidgetItem, QHeaderView, QInputDialog, QSizePolicy
)
from PySide6.QtGui import QIcon, QFont, QTextCursor
from PySide6.QtCore import Qt, QThread, Signal, QTimer

import config
import utils
import ai_core
import db
import word7
import wiki_engine      # LLM Wiki 引擎
import sync_to_sqlite   # Wiki → SQLite 同步器
import wiki_reader      # 从 MD 文件读取画像展示

# ===================== 字段显示名称映射 =====================
FIELD_DISPLAY_NAMES = {
    "basic_info": "基本信息",
    "项目基本信息": "项目信息",
    "项目组成员信息": "项目成员",
    "项目摘要": "项目摘",
    "resume_and_work_situation": "履历与工作",
    "review_opinions_and_commitments": "审核意见",
    "signatures_and_dates": "签章信息",
    "basic_info.name": "姓名",
    "basic_info.gender": "性别",
    "basic_info.ethnicity": "民族",
    "basic_info.unit_name": "单位名称",
    "basic_info.department_name": "院系",
    "basic_info.professional_title": "职称",
    "basic_info.mobile_phone": "手机",
    "basic_info.email": "邮箱",
}

METADATA_KEYS = {"document_type", "version"}


def _display_name(key):
    """返回可读的字段显示名"""
    if key in FIELD_DISPLAY_NAMES:
        return FIELD_DISPLAY_NAMES[key]
    if "_" in key:
        parts = key.split("_")
        return "".join(p.capitalize() if p.isascii() else p for p in parts)
    return key


def _card_gradient(key):
    """根据字段类型返回卡片顶栏渐变色"""
    gradients = {
        "basic_info": "stop:0 #667eea, stop:1 #764ba2",
        "项目基本信息": "stop:0 #4facfe, stop:1 #00f2fe",
        "项目组成员信息": "stop:0 #43e97b, stop:1 #38f9d7",
        "项目摘要": "stop:0 #fa709a, stop:1 #fee140",
        "resume_and_work_situation": "stop:0 #a18cd1, stop:1 #fbc2eb",
        "review_opinions_and_commitments": "stop:0 #ffecd2, stop:1 #fcb69f",
        "signatures_and_dates": "stop:0 #89f7fe, stop:1 #66a6ff",
    }
    return gradients.get(key, "stop:0 #667eea, stop:1 #764ba2")


def _card_icon(key):
    """返回字段对应的图标文字"""
    icons = {
        "basic_info": "👤",
        "项目基本信息": "📋",
        "项目组成员信息": "👥",
        "项目摘要": "📝",
        "resume_and_work_situation": "📚",
        "review_opinions_and_commitments": "✅",
        "signatures_and_dates": "✍️",
    }
    return icons.get(key, "📄")


def _make_badge(text, color_bg="#eef2fb", color_fg="#667eea"):
    """创建一个标签组件"""
    badge = QFrame()
    badge.setStyleSheet(f"""
        QFrame {{
            background: {color_bg};
            border: none;
            border-radius: 10px;
            padding: 2px 10px;
        }}
    """)
    label = QLabel(text)
    label.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {color_fg}; background: transparent;")
    layout = QHBoxLayout(badge)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(label)
    return badge


class WorkerThread(QThread):
    progress = Signal(int)
    message = Signal(str)
    log = Signal(str)
    done = Signal(bool, str)

    def __init__(self, func, *args, **kwargs):
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs

    def run(self):
        try:
            self.func(self, *self.args, **self.kwargs)
            self.done.emit(True, "完成")
        except Exception as e:
            msg = traceback.format_exc()
            self.done.emit(False, str(e) + "\n" + msg)


class ChatStreamThread(QThread):
    chunk = Signal(str)
    done = Signal(bool, str)

    def __init__(self, messages):
        super().__init__()
        self.messages = messages

    def run(self):
        try:
            stream = word7.client.chat.completions.create(
                model=word7.MODEL,
                messages=self.messages,
                stream=True,
                temperature=0.7
            )

            collected = []
            for event in stream:
                if not event.choices:
                    continue
                delta = event.choices[0].delta
                text = delta.content if delta else None
                if text:
                    collected.append(text)
                    self.chunk.emit(text)

            self.done.emit(True, "".join(collected))
        except Exception as e:
            self.done.emit(False, str(e))


class PrivacyDialog(QDialog):
    """隐私信息管理对话框"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("隐私信息管理")
        self.resize(720, 520)
        self.setStyleSheet("""
            QDialog {
                background: #f8f9fc;
            }
            QTableWidget {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 8px;
                gridline-color: #eef1f7;
                font-size: 13px;
            }
            QTableWidget::item {
                padding: 6px 10px;
            }
            QHeaderView::section {
                background: #eef1f7;
                color: #3a4a6b;
                font-weight: 600;
                font-size: 13px;
                padding: 8px;
                border: none;
                border-bottom: 2px solid #dde2ef;
            }
        """)
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(20, 20, 20, 20)

        # 标题
        title = QLabel("隐私信息管理")
        title.setStyleSheet("font-size: 18px; font-weight: 700; color: #2c3e6b;")
        layout.addWidget(title)

        # 说明标签
        info_label = QLabel(
            "在这里添加不希望被 AI 获取的隐私信息。填写后，简历中的这些信息会被自动替换为【字段名】，保护您的隐私。"
        )
        info_label.setStyleSheet("color: #6b7a99; font-size: 12px; margin-bottom: 6px; padding: 10px 14px; background: #eef2fb; border-radius: 8px;")
        info_label.setWordWrap(True)
        layout.addWidget(info_label)

        # 表格
        self.table = QTableWidget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["字段名称", "隐私内容（填写后生效）", "操作"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Fixed)
        self.table.setColumnWidth(2, 90)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(300)
        layout.addWidget(self.table)

        # 按钮区
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)

        self.add_btn = QPushButton("添加字段")
        self.add_btn.setStyleSheet("""
            QPushButton {
                background: #eef1f7;
                color: #3a4a6b;
                font-weight: 600;
                padding: 8px 16px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover {
                background: #dde2ef;
            }
        """)
        self.add_btn.clicked.connect(self.add_field)
        btn_layout.addWidget(self.add_btn)

        btn_layout.addStretch()

        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setStyleSheet("""
            QPushButton {
                background: white;
                color: #5a6a8a;
                font-weight: 600;
                padding: 8px 20px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover {
                background: #f5f6fa;
            }
        """)
        self.cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(self.cancel_btn)

        self.save_btn = QPushButton("保存配置")
        self.save_btn.clicked.connect(self.save_config)
        self.save_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                color: white;
                font-weight: 600;
                padding: 8px 24px;
                border-radius: 8px;
                font-size: 13px;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5a72d4, stop:1 #6a3f96);
            }
        """)
        btn_layout.addWidget(self.save_btn)

        layout.addLayout(btn_layout)
        
        # 加载配置
        self.load_config()
        
    def load_config(self):
        """从数据库加载隐私配置"""
        self.table.setRowCount(0)
        privacy_list = db.get_privacy_config()
        for item in privacy_list:
            self.add_row_to_table(item['field_name'], item.get('field_value', ''))
            
    def add_row_to_table(self, field_name='', field_value=''):
        """添加一行到表格"""
        row = self.table.rowCount()
        self.table.insertRow(row)
        
        # 字段名称
        name_item = QTableWidgetItem(field_name)
        name_item.setFlags(name_item.flags() | Qt.ItemIsEditable)
        self.table.setItem(row, 0, name_item)
        
        # 隐私内容
        value_item = QTableWidgetItem(field_value)
        value_item.setFlags(value_item.flags() | Qt.ItemIsEditable)
        self.table.setItem(row, 1, value_item)
        
        # 删除按钮
        delete_btn = QPushButton("删除")
        delete_btn.setStyleSheet("""
            QPushButton {
                background: #fee2e2;
                color: #dc2626;
                border-radius: 6px;
                padding: 4px 12px;
                font-size: 12px;
                font-weight: 600;
                border: 1px solid #fecaca;
            }
            QPushButton:hover {
                background: #fecaca;
            }
        """)
        delete_btn.clicked.connect(lambda checked, r=row: self.delete_row(r))
        self.table.setCellWidget(row, 2, delete_btn)
        
    def add_field(self):
        """添加新字段"""
        field_name, ok = QInputDialog.getText(self, "添加字段", "请输入字段名称（如：微信号、家庭住址等）：")
        if ok and field_name.strip():
            # 再次询问隐私内容
            field_value, ok2 = QInputDialog.getText(self, "填写隐私内容", f"请输入【{field_name.strip()}】的隐私内容：")
            if not ok2:
                field_value = ''
            self.add_row_to_table(field_name.strip(), field_value.strip())
            
    def delete_row(self, row):
        """删除指定行"""
        self.table.removeRow(row)
        
    def save_config(self):
        """保存配置到数据库"""
        # 查找并提交正在编辑的单元格数据
        # 当用户正在编辑单元格时，焦点在一个 QLineEdit 上
        focus_widget = QApplication.focusWidget()
        if focus_widget and isinstance(focus_widget, QLineEdit):
            # 找到当前编辑的索引
            current_index = self.table.currentIndex()
            if current_index.isValid():
                # 获取编辑器文本并提交
                editor_text = focus_widget.text()
                name_item = self.table.item(current_index.row(), current_index.column())
                if name_item:
                    name_item.setText(editor_text)
        
        privacy_list = []
        for row in range(self.table.rowCount()):
            name_item = self.table.item(row, 0)
            value_item = self.table.item(row, 1)
            
            field_name = name_item.text().strip() if name_item else ''
            field_value = value_item.text().strip() if value_item else ''
            
            if field_name:
                privacy_list.append({
                    'field_name': field_name,
                    'field_value': field_value,
                    'display_order': row
                })

        if not privacy_list:
            QMessageBox.warning(self, "警告", "至少需要保留一个隐私字段！")
            return

        db.save_privacy_config(privacy_list)
        QMessageBox.information(self, "保存成功", "隐私信息配置已保存！\n\n下次解析简历时，这些隐私信息会被自动过滤。")
        self.accept()


class DesktopResumeApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AI 简历填表助手")
        self.setWindowIcon(QIcon())

        db.init_db()

        self.tabs = QTabWidget()
        self.tabs.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setCentralWidget(self.tabs)
        self.setMinimumSize(1100, 700)

        self.create_data_tab()
        self.create_profile_tab()
        self.create_word_tab()
        self.create_chat_tab()

        # 启动时从磁盘加载历史AI配置（如果存在）
        self.load_user_api_config()

        self.tabs.setStyleSheet("""
            QTabBar::tab {
                height: 44px;
                width: 180px;
                font-size: 13px;
                font-weight: 500;
                margin: 4px 2px;
                color: #6b7a99;
                background: transparent;
                border: none;
                border-bottom: 3px solid transparent;
                padding: 0 16px;
            }
            QTabBar::tab:selected {
                color: #667eea;
                font-weight: 700;
                border-bottom: 3px solid #667eea;
                background: transparent;
            }
            QTabBar::tab:hover {
                color: #4a5a8a;
                background: #f0f2f8;
            }
            QTabWidget::pane {
                border: 1px solid #e2e6f0;
                background: #f8f9fc;
                border-radius: 10px;
                top: -1px;
            }
        """)

        self.setStyleSheet("""
            QMainWindow {
                background-color: #f0f2f8;
            }
            QLabel {
                font-size: 13px;
                color: #3a4a6b;
            }
            QLineEdit {
                font-size: 13px;
                padding: 8px 12px;
                border: 1px solid #dde2ef;
                border-radius: 8px;
                background: white;
                color: #2c3e6b;
            }
            QLineEdit:focus {
                border-color: #667eea;
            }
            QLineEdit:read-only {
                background: #f5f6fa;
            }
            QComboBox {
                font-size: 13px;
                padding: 8px 12px;
                border: 1px solid #dde2ef;
                border-radius: 8px;
                background: white;
            }
            QTreeWidget {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 8px;
                font-size: 13px;
            }
            QTextEdit {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 8px;
                font-size: 13px;
            }
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                color: white;
                font-weight: 600;
                font-size: 13px;
                padding: 9px 18px;
                border-radius: 8px;
                border: none;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5a72d4, stop:1 #6a3f96);
            }
            QPushButton:pressed {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4e66c2, stop:1 #5e358a);
            }
            QPushButton:disabled {
                background: #c5cae0;
                color: #8a92b0;
            }
            QProgressBar {
                height: 10px;
                border: none;
                border-radius: 5px;
                background: #e2e6f0;
                text-align: center;
                font-size: 0px;
            }
            QProgressBar::chunk {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                border-radius: 5px;
            }
            QScrollArea {
                border: none;
                background: transparent;
            }
            QPlainTextEdit {
                font-family: 'Menlo', 'Consolas', 'Courier New', monospace;
                font-size: 12px;
                background: #1e2235;
                color: #c8d3e8;
                border: 1px solid #2d3348;
                border-radius: 8px;
                padding: 8px;
                selection-background-color: #3d4466;
            }
            QCheckBox {
                font-size: 13px;
                spacing: 6px;
            }
            QCheckBox::indicator {
                width: 18px;
                height: 18px;
                border-radius: 4px;
                border: 2px solid #c5cae0;
                background: white;
            }
            QCheckBox::indicator:checked {
                background: #667eea;
                border-color: #667eea;
            }
            QSplitter::handle {
                background: #e2e6f0;
                width: 1px;
            }
        """)

        # 窗口默认尺寸（小于布局最小尺寸时会被覆盖，QTimer延迟强制设置）
        QTimer.singleShot(0, self._apply_window_size)
        QTimer.singleShot(50, self._apply_window_size)  # 二次尝试，等布局稳定

        # 启动时自动加载画像数据
        QTimer.singleShot(100, self.load_profile)

    def _apply_window_size(self):
        """强制设置窗口尺寸——布局最小约束已经交由滚动区消化"""
        self.resize(1200, 900)

    def showEvent(self, event):
        super().showEvent(event)
        # 窗口显示后再次强制调整（此时布局已完全计算完毕）
        QTimer.singleShot(0, self._apply_window_size)

    def create_data_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 顶部横幅
        header = QFrame()
        header.setStyleSheet("""
            QFrame {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                border: none;
            }
        """)
        header.setFixedHeight(56)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 0, 24, 0)
        header_title = QLabel("资料上传解析")
        header_title.setStyleSheet("color: white; font-size: 18px; font-weight: 700; background: transparent;")
        header_sub = QLabel("上传简历文件，AI 自动识别并提取信息")
        header_sub.setStyleSheet("color: rgba(255,255,255,0.75); font-size: 12px; background: transparent;")
        header_layout.addWidget(header_title)
        header_layout.addWidget(header_sub)
        header_layout.addStretch()
        layout.addWidget(header)

        # 主体内容区
        body = QWidget()
        body.setStyleSheet("background: #f8f9fc;")
        top = QHBoxLayout(body)
        top.setContentsMargins(16, 16, 16, 16)
        top.setSpacing(16)

        # 左侧：文件卡片展示区
        left_panel = QFrame()
        left_panel.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 12px;
            }
        """)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(16, 16, 16, 16)
        left_layout.setSpacing(8)

        left_header = QLabel("已上传文件")
        left_header.setStyleSheet("font-size: 15px; font-weight: 700; color: #2c3e6b; padding-bottom: 4px;")
        left_layout.addWidget(left_header)

        self.file_cards_widget = QWidget()
        self.file_cards_layout = QVBoxLayout(self.file_cards_widget)
        self.file_cards_layout.setSpacing(8)
        self.file_cards_layout.setContentsMargins(0, 0, 0, 0)

        self.file_cards_scroll = QScrollArea()
        self.file_cards_scroll.setWidgetResizable(True)
        self.file_cards_scroll.setWidget(self.file_cards_widget)
        self.file_cards_scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        left_layout.addWidget(self.file_cards_scroll)

        top.addWidget(left_panel, 3)

        # 右侧：控制面板
        side_panel = QFrame()
        side_panel.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 12px;
            }
        """)
        side_panel.setFixedWidth(340)
        side = QVBoxLayout(side_panel)
        side.setContentsMargins(16, 16, 16, 16)
        side.setSpacing(10)

        # --- 文件操作区 ---
        section_label = QLabel("文件操作")
        section_label.setStyleSheet("font-size: 13px; font-weight: 700; color: #667eea; letter-spacing: 1px;")
        side.addWidget(section_label)

        self.pick_button = QPushButton("上传简历文件")
        self.pick_button.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                color: white;
                font-weight: 600;
                font-size: 13px;
                padding: 10px 16px;
                border-radius: 8px;
                border: none;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5a72d4, stop:1 #6a3f96);
            }
        """)
        self.pick_button.clicked.connect(self.select_files)
        side.addWidget(self.pick_button)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.delete_button = QPushButton("删除选中")
        self.delete_button.setStyleSheet("""
            QPushButton {
                background: #fee2e2;
                color: #dc2626;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 12px;
                border-radius: 8px;
                border: 1px solid #fecaca;
            }
            QPushButton:hover {
                background: #fecaca;
            }
        """)
        self.delete_button.clicked.connect(self.delete_selected_files)
        btn_row.addWidget(self.delete_button)

        self.clear_db_button = QPushButton("清空数据库")
        self.clear_db_button.setStyleSheet("""
            QPushButton {
                background: #fef3c7;
                color: #b45309;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 12px;
                border-radius: 8px;
                border: 1px solid #fde68a;
            }
            QPushButton:hover {
                background: #fde68a;
            }
        """)
        self.clear_db_button.clicked.connect(self.clear_all_database)
        btn_row.addWidget(self.clear_db_button)
        side.addLayout(btn_row)

        self.parse_button = QPushButton("开始解析")
        self.parse_button.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #10b981, stop:1 #059669);
                color: white;
                font-weight: 700;
                font-size: 14px;
                padding: 11px 16px;
                border-radius: 8px;
                border: none;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0ea574, stop:1 #048558);
            }
            QPushButton:disabled {
                background: #c5cae0;
            }
        """)
        self.parse_button.clicked.connect(self.start_parse)
        side.addWidget(self.parse_button)

        # 分隔线
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("background: #eef1f7; max-height: 1px;")
        side.addWidget(sep)

        # --- AI 配置区 ---
        section_label2 = QLabel("AI 接口配置")
        section_label2.setStyleSheet("font-size: 13px; font-weight: 700; color: #667eea; letter-spacing: 1px;")
        side.addWidget(section_label2)

        self.api_base_url = QLineEdit()
        self.api_base_url.setPlaceholderText("接口地址（留空使用默认）")
        side.addWidget(self.api_base_url)
        self.api_key_input = QLineEdit()
        self.api_key_input.setPlaceholderText("API 密钥（留空使用默认）")
        self.api_key_input.setEchoMode(QLineEdit.Password)
        side.addWidget(self.api_key_input)
        self.model_name_input = QLineEdit()
        self.model_name_input.setPlaceholderText("模型名称（留空使用默认）")
        side.addWidget(self.model_name_input)

        self.apply_ai_config_btn = QPushButton("应用配置")
        self.apply_ai_config_btn.setStyleSheet("""
            QPushButton {
                background: #eef1f7;
                color: #3a4a6b;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 12px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover {
                background: #dde2ef;
            }
        """)
        self.apply_ai_config_btn.clicked.connect(self.apply_ai_config)
        side.addWidget(self.apply_ai_config_btn)

        # 分隔线
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.HLine)
        sep2.setStyleSheet("background: #eef1f7; max-height: 1px;")
        side.addWidget(sep2)

        # --- 隐私控制区 ---
        section_label3 = QLabel("隐私保护")
        section_label3.setStyleSheet("font-size: 13px; font-weight: 700; color: #667eea; letter-spacing: 1px;")
        side.addWidget(section_label3)

        self.manage_privacy_btn = QPushButton("管理隐私信息")
        self.manage_privacy_btn.clicked.connect(self.open_privacy_dialog)
        self.manage_privacy_btn.setStyleSheet("""
            QPushButton {
                background: #eef1f7;
                color: #3a4a6b;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 12px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover {
                background: #dde2ef;
            }
        """)
        side.addWidget(self.manage_privacy_btn)

        hint_label = QLabel("填写的隐私信息会在发送给 AI 时自动替换为【字段名】")
        hint_label.setStyleSheet("color: #8a92b0; font-size: 11px;")
        hint_label.setWordWrap(True)
        side.addWidget(hint_label)

        # 分隔线
        sep3 = QFrame()
        sep3.setFrameShape(QFrame.HLine)
        sep3.setStyleSheet("background: #eef1f7; max-height: 1px;")
        side.addWidget(sep3)

        # --- 状态和日志 ---
        self.progress_data = QProgressBar()
        self.progress_data.setValue(0)
        self.progress_data.setFixedHeight(8)
        side.addWidget(self.progress_data)

        self.status_data = QLabel("就绪")
        self.status_data.setStyleSheet("font-size: 12px; color: #6b7a99;")
        side.addWidget(self.status_data)

        log_label = QLabel("处理日志")
        log_label.setStyleSheet("font-size: 12px; font-weight: 600; color: #6b7a99;")
        side.addWidget(log_label)

        self.parse_log = QPlainTextEdit()
        self.parse_log.setMinimumHeight(180)
        self.parse_log.setReadOnly(True)
        side.addWidget(self.parse_log)

        side.addStretch(1)
        top.addWidget(side_panel)

        layout.addWidget(body)
        tab.setLayout(layout)
        self.tabs.addTab(tab, "资料上传解析")

        self.selected_files = set()
        self.load_uploaded_list()

    def apply_ai_config(self):
        url = self.api_base_url.text().strip()
        key = self.api_key_input.text().strip()
        model = self.model_name_input.text().strip()

        result = ai_core.set_api_config(api_key=key or None, base_url=url or None, model_name=model or None)

        if result.get('success'):
            word7.set_api_config(api_key=key or None, base_url=url or None, model_name=model or None)
            self.status_data.setText(f"已应用配置，模型={word7.MODEL}")
            self._append_parse_log(
                f"[{datetime.now().strftime('%H:%M:%S')}] 已应用AI配置：base_url={url or config.BASE_URL} model={model or config.MODEL_NAME}（api_key已隐藏）"
            )
        else:
            self.status_data.setText("AI 配置验证失败")
            QMessageBox.warning(self, "API验证失败", f"API验证失败：{result.get('message')}")
            self._append_parse_log(f"[{datetime.now().strftime('%H:%M:%S')}] API验证失败：{result.get('message')}")

    def load_user_api_config(self):
        cfg = ai_core.load_api_config()
        self.api_base_url.setText(cfg.get('base_url', ''))
        self.api_key_input.setText(cfg.get('api_key', ''))
        self.model_name_input.setText(cfg.get('model_name', ''))

        word7.set_api_config(api_key=cfg.get('api_key'), base_url=cfg.get('base_url'), model_name=cfg.get('model_name'))
        self.status_data.setText(f"已载入配置，模型={word7.MODEL}")

        masked_cfg = cfg.copy()
        if 'api_key' in masked_cfg and masked_cfg['api_key']:
            masked_cfg['api_key'] = '*****' + masked_cfg['api_key'][-4:]

        self._append_parse_log(f"[{datetime.now().strftime('%H:%M:%S')}] 已从磁盘加载AI配置：{masked_cfg}")

    def open_privacy_dialog(self):
        """打开隐私管理对话框"""
        dialog = PrivacyDialog(self)
        if dialog.exec():
            # 对话框关闭后刷新显示
            self._append_parse_log(f"[{datetime.now().strftime('%H:%M:%S')}] 隐私信息配置已更新")

    def create_profile_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 顶部横幅
        header = QFrame()
        header.setStyleSheet("""
            QFrame {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                border: none;
            }
        """)
        header.setFixedHeight(56)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 0, 24, 0)
        header_title = QLabel("个人画像")
        header_title.setStyleSheet("color: white; font-size: 18px; font-weight: 700; background: transparent;")
        header_sub = QLabel("查看和编辑 AI 提取的简历信息")
        header_sub.setStyleSheet("color: rgba(255,255,255,0.75); font-size: 12px; background: transparent;")
        header_layout.addWidget(header_title)
        header_layout.addWidget(header_sub)
        header_layout.addStretch()
        layout.addWidget(header)

        # 主体
        body = QWidget()
        body.setStyleSheet("background: #f8f9fc;")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(16, 16, 16, 16)
        body_layout.setSpacing(12)

        # 个人信息摘要卡片
        summary_card = QFrame()
        summary_card.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 12px;
            }
        """)
        summary_layout = QHBoxLayout(summary_card)
        summary_layout.setContentsMargins(20, 14, 20, 14)
        summary_layout.setSpacing(24)

        self.lbl_name = QLabel("姓名: -")
        self.lbl_phone = QLabel("电话: -")
        self.lbl_email = QLabel("邮箱: -")
        self.lbl_title = QLabel("职位: -")
        for item in [self.lbl_name, self.lbl_phone, self.lbl_email, self.lbl_title]:
            item.setStyleSheet("font-size: 14px; font-weight: 600; color: #2c3e6b;")
            summary_layout.addWidget(item)
        summary_layout.addStretch()

        # 状态和快捷按钮
        self.profile_status = QLabel("就绪")
        self.profile_status.setStyleSheet("font-size: 12px; color: #8a92b0;")
        summary_layout.addWidget(self.profile_status)

        body_layout.addWidget(summary_card)

        # 隐私信息展示区（可折叠）
        self.privacy_collapsed = True
        self.privacy_info_widget = QFrame()
        self.privacy_info_widget.setStyleSheet("""
            QFrame#privacyFrame {
                background: #fff7ed;
                border: 1px solid #fed7aa;
                border-radius: 10px;
            }
        """)
        self.privacy_info_widget.setObjectName("privacyFrame")
        privacy_layout = QVBoxLayout(self.privacy_info_widget)
        privacy_layout.setContentsMargins(16, 10, 16, 10)
        privacy_layout.setSpacing(6)

        # 可点击的标题栏
        self.privacy_toggle_btn = QPushButton("▶  已配置的隐私信息")
        self.privacy_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.privacy_toggle_btn.setStyleSheet("""
            QPushButton {
                text-align: left;
                font-size: 13px;
                font-weight: 700;
                color: #b45309;
                background: transparent;
                border: none;
                padding: 4px 0;
            }
            QPushButton:hover {
                color: #92400e;
            }
        """)
        self.privacy_toggle_btn.clicked.connect(self._toggle_privacy)
        privacy_layout.addWidget(self.privacy_toggle_btn)

        self.privacy_display = QTextEdit()
        self.privacy_display.setReadOnly(True)
        self.privacy_display.setMaximumHeight(80)
        self.privacy_display.setStyleSheet("""
            QTextEdit {
                background: transparent;
                border: none;
                font-size: 12px;
                color: #92400e;
            }
        """)
        self.privacy_display.setVisible(False)  # 默认折叠
        privacy_layout.addWidget(self.privacy_display)

        body_layout.addWidget(self.privacy_info_widget)

        # 卡片区域
        self.profile_cards = QScrollArea()
        self.profile_cards.setWidgetResizable(True)
        self.profile_cards.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.profile_cards.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.profile_cards.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        self.card_container = QWidget()
        self.card_layout = QGridLayout(self.card_container)
        self.card_layout.setSpacing(18)
        self.card_layout.setContentsMargins(8, 8, 8, 8)
        self.card_layout.setColumnStretch(0, 1)
        self.card_layout.setColumnStretch(1, 1)

        self.card_container.setLayout(self.card_layout)
        self.profile_cards.setWidget(self.card_container)
        body_layout.addWidget(self.profile_cards)

        self.profile_edit = None

        # 底部按钮栏
        btn_bar = QFrame()
        btn_bar.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 10px;
            }
        """)
        btn_layout = QHBoxLayout(btn_bar)
        btn_layout.setContentsMargins(16, 10, 16, 10)
        btn_layout.setSpacing(10)

        self.load_profile_btn = QPushButton("加载简历")
        self.load_profile_btn.setStyleSheet("""
            QPushButton {
                background: #eef1f7;
                color: #3a4a6b;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 16px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover { background: #dde2ef; }
        """)
        self.load_profile_btn.clicked.connect(self.load_profile)
        btn_layout.addWidget(self.load_profile_btn)

        self.save_profile_btn = QPushButton("保存修改")
        self.save_profile_btn.clicked.connect(self.save_profile)
        btn_layout.addWidget(self.save_profile_btn)

        self.export_profile_btn = QPushButton("导出 JSON")
        self.export_profile_btn.setStyleSheet("""
            QPushButton {
                background: #eef1f7;
                color: #3a4a6b;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 16px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover { background: #dde2ef; }
        """)
        self.export_profile_btn.clicked.connect(self.export_profile)
        btn_layout.addWidget(self.export_profile_btn)

        self.quick_refresh_btn = QPushButton("刷新显示")
        self.quick_refresh_btn.setStyleSheet("""
            QPushButton {
                background: #eef1f7;
                color: #3a4a6b;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 16px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover { background: #dde2ef; }
        """)
        self.quick_refresh_btn.clicked.connect(self.refresh_profile_tree)
        btn_layout.addWidget(self.quick_refresh_btn)

        btn_layout.addStretch()
        body_layout.addWidget(btn_bar)

        layout.addWidget(body)
        tab.setLayout(layout)
        self.tabs.addTab(tab, "个人画像")

        # 切换到简历页面时自动加载
        self.tabs.currentChanged.connect(self.on_tab_changed)

    def on_tab_changed(self, index):
        if "个人画像" in self.tabs.tabText(index):
            self.load_profile()
    
    def _toggle_privacy(self):
        """切换隐私信息板块的展开/折叠"""
        self.privacy_collapsed = not self.privacy_collapsed
        if self.privacy_collapsed:
            self.privacy_display.setVisible(False)
            self.privacy_toggle_btn.setText("▶  已配置的隐私信息")
        else:
            self.privacy_display.setVisible(True)
            self.privacy_toggle_btn.setText("▼  已配置的隐私信息")

    def update_privacy_display(self):
        """更新隐私信息显示"""
        privacy_config = db.get_privacy_config()
        if privacy_config:
            display_text = ""
            for item in privacy_config:
                field_name = item['field_name']
                field_value = item.get('field_value', '')
                if field_value:
                    display_text += f"✓ {field_name}: {field_value}\n"
                else:
                    display_text += f"○ {field_name}: (未填写，将使用正则匹配过滤)\n"
            self.privacy_display.setText(display_text)
        else:
            self.privacy_display.setText("暂无隐私信息配置")

    def create_word_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 顶部横幅
        header = QFrame()
        header.setStyleSheet("""
            QFrame {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                border: none;
            }
        """)
        header.setFixedHeight(56)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 0, 24, 0)
        header_title = QLabel("Word 自动填表")
        header_title.setStyleSheet("color: white; font-size: 18px; font-weight: 700; background: transparent;")
        header_sub = QLabel("选择模板，AI 根据简历数据自动填充表格")
        header_sub.setStyleSheet("color: rgba(255,255,255,0.75); font-size: 12px; background: transparent;")
        header_layout.addWidget(header_title)
        header_layout.addWidget(header_sub)
        header_layout.addStretch()
        layout.addWidget(header)

        # 主体
        body = QWidget()
        body.setStyleSheet("background: #f8f9fc;")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(16, 16, 16, 16)
        body_layout.setSpacing(12)

        # 模板选择卡片
        template_card = QFrame()
        template_card.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 12px;
            }
        """)
        template_inner = QVBoxLayout(template_card)
        template_inner.setContentsMargins(16, 14, 16, 14)
        template_inner.setSpacing(10)

        template_label = QLabel("模板文件")
        template_label.setStyleSheet("font-size: 13px; font-weight: 700; color: #667eea; letter-spacing: 1px;")
        template_inner.addWidget(template_label)

        template_layout = QHBoxLayout()
        template_layout.setSpacing(10)
        self.template_path = QLineEdit()
        self.template_path.setReadOnly(True)
        self.template_path.setPlaceholderText("请选择 Word 模板文件 (.docx)")
        template_layout.addWidget(self.template_path)

        self.choose_template_btn = QPushButton("选择模板")
        self.choose_template_btn.setStyleSheet("""
            QPushButton {
                background: #eef1f7;
                color: #3a4a6b;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 16px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover { background: #dde2ef; }
        """)
        self.choose_template_btn.clicked.connect(self.select_word_template)
        template_layout.addWidget(self.choose_template_btn)
        template_inner.addLayout(template_layout)

        self.word_status = QLabel("就绪")
        self.word_status.setStyleSheet("font-size: 12px; color: #8a92b0;")
        template_inner.addWidget(self.word_status)

        body_layout.addWidget(template_card)

        # 表格预览
        preview_card = QFrame()
        preview_card.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 12px;
            }
        """)
        preview_inner = QVBoxLayout(preview_card)
        preview_inner.setContentsMargins(16, 14, 16, 14)
        preview_inner.setSpacing(8)

        preview_label = QLabel("表格预览")
        preview_label.setStyleSheet("font-size: 13px; font-weight: 700; color: #667eea; letter-spacing: 1px;")
        preview_inner.addWidget(preview_label)

        self.preview_box = QListWidget()
        self.preview_box.setStyleSheet("""
            QListWidget {
                background: #fafbfe;
                border: 1px solid #e8ecf5;
                border-radius: 8px;
                font-size: 13px;
                padding: 4px;
            }
            QListWidget::item {
                padding: 6px 10px;
                border-radius: 4px;
            }
            QListWidget::item:hover {
                background: #eef1fb;
            }
        """)
        preview_inner.addWidget(self.preview_box)

        body_layout.addWidget(preview_card)

        # 操作按钮和进度
        action_card = QFrame()
        action_card.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 12px;
            }
        """)
        action_inner = QVBoxLayout(action_card)
        action_inner.setContentsMargins(16, 14, 16, 14)
        action_inner.setSpacing(10)

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)

        self.start_fill_btn = QPushButton("开始 AI 填充")
        self.start_fill_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #10b981, stop:1 #059669);
                color: white;
                font-weight: 700;
                font-size: 14px;
                padding: 11px 24px;
                border-radius: 8px;
                border: none;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0ea574, stop:1 #048558);
            }
            QPushButton:disabled {
                background: #c5cae0;
            }
        """)
        self.start_fill_btn.clicked.connect(self.start_word_fill)
        btn_layout.addWidget(self.start_fill_btn)

        self.save_word_btn = QPushButton("保存填充后的 Word")
        self.save_word_btn.setEnabled(False)
        self.save_word_btn.setStyleSheet("""
            QPushButton {
                background: #eef1f7;
                color: #3a4a6b;
                font-weight: 600;
                font-size: 13px;
                padding: 11px 20px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover { background: #dde2ef; }
            QPushButton:disabled {
                background: #f0f1f5;
                color: #b0b8d0;
            }
        """)
        self.save_word_btn.clicked.connect(self.save_filled_word)
        btn_layout.addWidget(self.save_word_btn)

        btn_layout.addStretch()

        self.word_progress = QProgressBar()
        self.word_progress.setValue(0)
        self.word_progress.setFixedWidth(200)
        self.word_progress.setFixedHeight(8)
        btn_layout.addWidget(self.word_progress)

        action_inner.addLayout(btn_layout)
        body_layout.addWidget(action_card)

        # 日志区
        log_card = QFrame()
        log_card.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 12px;
            }
        """)
        log_inner = QVBoxLayout(log_card)
        log_inner.setContentsMargins(16, 14, 16, 14)
        log_inner.setSpacing(8)

        log_label = QLabel("处理日志")
        log_label.setStyleSheet("font-size: 13px; font-weight: 700; color: #667eea; letter-spacing: 1px;")
        log_inner.addWidget(log_label)

        self.word_log = QPlainTextEdit()
        self.word_log.setMinimumHeight(160)
        self.word_log.setReadOnly(True)
        log_inner.addWidget(self.word_log)

        body_layout.addWidget(log_card)

        layout.addWidget(body)
        tab.setLayout(layout)
        self.tabs.addTab(tab, "Word 自动填表")

        self.filled_doc = None

    def create_chat_tab(self):
        tab = QWidget()
        tab.setStyleSheet("background: #f8f9fc;")
        root_layout = QHBoxLayout(tab)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        splitter = QSplitter(Qt.Horizontal)

        # 左侧：会话列表
        left_panel = QFrame()
        left_panel.setStyleSheet("""
            QFrame {
                background: white;
                border-right: 1px solid #e2e6f0;
            }
        """)
        left_panel.setFixedWidth(260)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(12, 16, 12, 12)
        left_layout.setSpacing(10)

        left_header = QLabel("会话历史")
        left_header.setStyleSheet("font-size: 15px; font-weight: 700; color: #2c3e6b;")
        left_layout.addWidget(left_header)

        self.chat_session_list = QListWidget()
        self.chat_session_list.setStyleSheet("""
            QListWidget {
                background: transparent;
                border: none;
                font-size: 13px;
                outline: none;
            }
            QListWidget::item {
                padding: 10px 12px;
                border-radius: 8px;
                margin: 2px 0;
                color: #4a5a8a;
            }
            QListWidget::item:hover {
                background: #f0f2f8;
            }
            QListWidget::item:selected {
                background: #eef1fb;
                color: #667eea;
                font-weight: 600;
            }
        """)
        self.chat_session_list.currentRowChanged.connect(self.on_chat_session_changed)
        left_layout.addWidget(self.chat_session_list)

        left_btns = QHBoxLayout()
        left_btns.setSpacing(8)

        self.chat_new_btn = QPushButton("新建")
        self.chat_new_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                color: white;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 14px;
                border-radius: 8px;
                border: none;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5a72d4, stop:1 #6a3f96);
            }
        """)
        self.chat_new_btn.clicked.connect(self.create_new_chat_session)
        left_btns.addWidget(self.chat_new_btn)

        self.chat_del_btn = QPushButton("删除")
        self.chat_del_btn.setStyleSheet("""
            QPushButton {
                background: #fee2e2;
                color: #dc2626;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 14px;
                border-radius: 8px;
                border: 1px solid #fecaca;
            }
            QPushButton:hover {
                background: #fecaca;
            }
        """)
        self.chat_del_btn.clicked.connect(self.delete_current_chat_session)
        left_btns.addWidget(self.chat_del_btn)
        left_layout.addLayout(left_btns)

        # 右侧：聊天窗口
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(16, 12, 16, 16)
        right_layout.setSpacing(10)

        # 状态栏
        status_bar = QFrame()
        status_bar.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 8px;
            }
        """)
        status_bar_layout = QHBoxLayout(status_bar)
        status_bar_layout.setContentsMargins(14, 8, 14, 8)
        self.chat_status = QLabel("就绪")
        self.chat_status.setStyleSheet("font-size: 12px; color: #8a92b0;")
        status_bar_layout.addWidget(self.chat_status)
        right_layout.addWidget(status_bar)

        # 聊天视图
        self.chat_view = QTextEdit()
        self.chat_view.setReadOnly(True)
        self.chat_view.setStyleSheet("""
            QTextEdit {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 12px;
                padding: 12px;
                font-size: 13px;
                line-height: 1.6;
            }
        """)
        right_layout.addWidget(self.chat_view)

        # 输入区
        input_frame = QFrame()
        input_frame.setStyleSheet("""
            QFrame {
                background: white;
                border: 1px solid #e2e6f0;
                border-radius: 12px;
            }
        """)
        input_layout = QVBoxLayout(input_frame)
        input_layout.setContentsMargins(12, 10, 12, 10)
        input_layout.setSpacing(8)

        self.chat_input = QTextEdit()
        self.chat_input.setPlaceholderText("输入你的问题，支持多轮上下文...")
        self.chat_input.setMaximumHeight(90)
        self.chat_input.setStyleSheet("""
            QTextEdit {
                border: 1px solid #e8ecf5;
                border-radius: 8px;
                padding: 8px;
                font-size: 13px;
                background: #fafbfe;
            }
            QTextEdit:focus {
                border-color: #667eea;
            }
        """)
        input_layout.addWidget(self.chat_input)

        chat_btns = QHBoxLayout()
        chat_btns.setSpacing(8)

        self.chat_clear_btn = QPushButton("清空")
        self.chat_clear_btn.setStyleSheet("""
            QPushButton {
                background: #eef1f7;
                color: #6b7a99;
                font-weight: 600;
                font-size: 12px;
                padding: 7px 14px;
                border-radius: 8px;
                border: 1px solid #dde2ef;
            }
            QPushButton:hover { background: #dde2ef; }
        """)
        self.chat_clear_btn.clicked.connect(self.chat_input.clear)
        chat_btns.addWidget(self.chat_clear_btn)

        chat_btns.addStretch()

        self.chat_send_btn = QPushButton("发送")
        self.chat_send_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                color: white;
                font-weight: 700;
                font-size: 13px;
                padding: 8px 24px;
                border-radius: 8px;
                border: none;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5a72d4, stop:1 #6a3f96);
            }
            QPushButton:disabled {
                background: #c5cae0;
            }
        """)
        self.chat_send_btn.clicked.connect(self.send_chat_message)
        chat_btns.addWidget(self.chat_send_btn)

        input_layout.addLayout(chat_btns)
        right_layout.addWidget(input_frame)

        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setSizes([260, 860])
        splitter.setStyleSheet("QSplitter::handle { background: #e2e6f0; width: 1px; }")
        root_layout.addWidget(splitter)

        self.tabs.addTab(tab, "个人 AI 助理")

        self.chat_current_session_id = None
        self.chat_messages = []
        self.chat_stream_thread = None
        self.chat_stream_buffer = ""
        self.chat_stream_started = False
        self._chat_loading_sessions = False

        self.load_chat_sessions()

    def load_chat_sessions(self):
        self._chat_loading_sessions = True
        self.chat_session_list.clear()
        sessions = db.list_chat_sessions(limit=200)
        for session in sessions:
            label = f"{session['title']}  ({session['updated_at'].replace('T', ' ')})"
            item_text = label if len(label) <= 42 else label[:42] + "..."
            item = QListWidgetItem(item_text)
            item.setData(Qt.UserRole, session['id'])
            self.chat_session_list.addItem(item)
        self._chat_loading_sessions = False

        if self.chat_session_list.count() == 0:
            self.create_new_chat_session(auto_select=True)
            return

        self.chat_session_list.setCurrentRow(0)

    def create_new_chat_session(self, auto_select=True):
        session_id = db.create_chat_session(title="新会话")
        self.load_chat_sessions()

        if auto_select:
            for i in range(self.chat_session_list.count()):
                item = self.chat_session_list.item(i)
                if item and item.data(Qt.UserRole) == session_id:
                    self.chat_session_list.setCurrentRow(i)
                    break

    def delete_current_chat_session(self):
        if self.chat_current_session_id is None:
            QMessageBox.information(self, "提示", "请先选择一个会话")
            return

        reply = QMessageBox.question(
            self,
            "确认删除",
            "确定删除当前会话及其历史消息吗？",
            QMessageBox.Yes | QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return

        db.delete_chat_session(self.chat_current_session_id)
        self.chat_current_session_id = None
        self.chat_messages = []
        self.chat_view.clear()
        self.load_chat_sessions()

    def on_chat_session_changed(self, row):
        if self._chat_loading_sessions:
            return
        if row < 0:
            self.chat_current_session_id = None
            self.chat_messages = []
            self.chat_view.clear()
            return

        item = self.chat_session_list.item(row)
        if not item:
            return
        session_id = item.data(Qt.UserRole)
        self.chat_current_session_id = session_id

        messages = db.get_chat_messages(session_id, limit=500)
        self.chat_messages = [{'role': m['role'], 'content': m['content']} for m in messages]
        self.render_chat_messages()

    def render_chat_messages(self):
        role_map = {
            'user': '你',
            'assistant': 'AI',
            'system': '系统'
        }

        blocks = []
        for msg in self.chat_messages:
            name = role_map.get(msg.get('role', ''), msg.get('role', ''))
            content = msg.get('content', '')
            if msg.get('role') == 'user':
                blocks.append(f"**{name}：**\n\n{content}")
            else:
                blocks.append(f"**{name}：**\n\n{content}")

        markdown_text = "\n\n---\n\n".join(blocks)
        self.chat_view.setMarkdown(markdown_text)
        self.chat_view.moveCursor(QTextCursor.End)

    def append_chat_message_to_view(self, role, content):
        self.render_chat_messages()

    def build_chat_system_prompt(self):
        profile = db.get_full_profile() or {}
        profile_json = json.dumps(profile, ensure_ascii=False, indent=2)

        # ---- Wiki 集成：尝试加入 wiki 上下文 ----
        wiki_context = ""
        try:
            wiki_context = wiki_engine.build_wiki_context()
        except Exception:
            wiki_context = ""
        # ---- Wiki 上下文结束 ----

        prompt = (
            "你是一个个人助手。请结合用户提供的信息进行回答，回答应准确，不能胡编乱造。\n"
            "如果信息不足，请明确指出并给出下一步建议。\n"
            "以下是用户个人信息JSON：\n"
            f"{profile_json}\n"
        )
        if wiki_context:
            prompt += f"\n以下是 Wiki 知识库摘要（结构化数据，含交叉引用和置信度）：\n{wiki_context}\n"
        return prompt

    def send_chat_message(self):
        if self.chat_stream_thread and self.chat_stream_thread.isRunning():
            QMessageBox.information(self, "提示", "AI正在回复中，请稍候")
            return

        text = self.chat_input.toPlainText().strip()
        if not text:
            return

        if self.chat_current_session_id is None:
            self.create_new_chat_session(auto_select=True)
            if self.chat_current_session_id is None:
                QMessageBox.warning(self, "会话创建失败", "无法创建聊天会话")
                return

        db.add_chat_message(self.chat_current_session_id, 'user', text)
        self.chat_messages.append({'role': 'user', 'content': text})
        self.render_chat_messages()
        self.chat_input.clear()

        # 首条消息后更新会话标题
        if len([m for m in self.chat_messages if m['role'] == 'user']) == 1:
            new_title = text.replace("\n", " ").strip()
            if len(new_title) > 20:
                new_title = new_title[:20] + "..."
            db.update_chat_session_title(self.chat_current_session_id, new_title or "新会话")
            self.load_chat_sessions()
            # 重新选中当前会话
            for i in range(self.chat_session_list.count()):
                item = self.chat_session_list.item(i)
                if item and item.data(Qt.UserRole) == self.chat_current_session_id:
                    self.chat_session_list.setCurrentRow(i)
                    break

        request_messages = [{'role': 'system', 'content': self.build_chat_system_prompt()}]
        request_messages.extend(self.chat_messages[-20:])

        self.chat_stream_buffer = ""
        self.chat_stream_started = False
        self.chat_send_btn.setEnabled(False)
        self.chat_status.setText(f"正在使用模型 {word7.MODEL} 生成回复...")

        self.chat_stream_thread = ChatStreamThread(request_messages)
        self.chat_stream_thread.chunk.connect(self.on_chat_stream_chunk)
        self.chat_stream_thread.done.connect(self.on_chat_stream_done)
        self.chat_stream_thread.start()

    def on_chat_stream_chunk(self, chunk_text):
        if not self.chat_stream_started:
            cursor = self.chat_view.textCursor()
            cursor.movePosition(QTextCursor.End)
            cursor.insertText("\n\nAI（正在输入...）\n")
            self.chat_view.setTextCursor(cursor)
            self.chat_stream_started = True

        self.chat_stream_buffer += chunk_text
        cursor = self.chat_view.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(chunk_text)
        self.chat_view.setTextCursor(cursor)
        self.chat_view.ensureCursorVisible()

    def on_chat_stream_done(self, ok, final_text):
        self.chat_send_btn.setEnabled(True)

        if not ok:
            self.chat_status.setText("回复失败")
            QMessageBox.warning(self, "AI回复失败", final_text)
            return

        self.chat_messages.append({'role': 'assistant', 'content': final_text})
        db.add_chat_message(self.chat_current_session_id, 'assistant', final_text)
        self.render_chat_messages()
        self.chat_status.setText("回复完成")

    def load_uploaded_list(self):
        while self.file_cards_layout.count():
            item = self.file_cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        
        self.selected_files = set()
        os.makedirs(config.UPLOAD_FOLDER, exist_ok=True)
        files = [f for f in os.listdir(config.UPLOAD_FOLDER) if not f.startswith(".")]
        
        if not files:
            empty_label = QLabel("暂无文件\n点击右侧「上传简历文件」按钮添加")
            empty_label.setStyleSheet("color: #b0b8d0; font-size: 14px; padding: 40px;")
            empty_label.setAlignment(Qt.AlignCenter)
            self.file_cards_layout.addWidget(empty_label)
            self.file_cards_layout.addStretch(1)
            return
        
        for fname in sorted(files):
            fpath = os.path.join(config.UPLOAD_FOLDER, fname)
            card = self._create_file_card(fname, fpath)
            self.file_cards_layout.addWidget(card)
        
        self.file_cards_layout.addStretch(1)

    def _create_file_card(self, fname, fpath):
        card = QFrame()
        card.setFrameShape(QFrame.StyledPanel)
        card.setStyleSheet("""
            QFrame {
                background: #fafbfe;
                border: 1px solid #e8ecf5;
                border-radius: 10px;
                padding: 6px;
            }
            QFrame:hover {
                border-color: #c5cae0;
                background: #f5f6fc;
            }
        """)
        card.setMinimumHeight(72)

        card_layout = QHBoxLayout(card)
        card_layout.setSpacing(12)
        card_layout.setContentsMargins(14, 10, 14, 10)

        try:
            fsize = os.path.getsize(fpath)
            if fsize > 1024*1024:
                fsize_str = f"{fsize / (1024*1024):.1f} MB"
            elif fsize > 1024:
                fsize_str = f"{fsize / 1024:.1f} KB"
            else:
                fsize_str = f"{fsize} B"
        except:
            fsize_str = "未知"

        try:
            mtime = os.path.getmtime(fpath)
            mtime_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
        except:
            mtime_str = "未知"

        ext = os.path.splitext(fname)[1].upper().lstrip(".")
        if not ext:
            ext = "FILE"

        # 文件类型图标区
        icon_label = QLabel(ext[:3])
        icon_label.setAlignment(Qt.AlignCenter)
        icon_label.setFixedSize(44, 44)
        icon_label.setStyleSheet("""
            background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #eef1fb, stop:1 #dde3f7);
            color: #667eea;
            font-weight: 800;
            font-size: 11px;
            border-radius: 8px;
        """)
        card_layout.addWidget(icon_label)

        info_layout = QVBoxLayout()
        info_layout.setSpacing(3)

        fname_label = QLabel(fname)
        fname_label.setStyleSheet("font-weight: 700; color: #2c3e6b; font-size: 13px;")
        fname_label.setWordWrap(True)
        info_layout.addWidget(fname_label)

        meta_label = QLabel(f"{fsize_str}  ·  {mtime_str}")
        meta_label.setStyleSheet("color: #8a92b0; font-size: 11px;")
        info_layout.addWidget(meta_label)

        card_layout.addLayout(info_layout, 1)

        checkbox = QCheckBox()
        checkbox.toggled.connect(lambda checked, f=fname: self._toggle_file_select(f, checked))
        card_layout.addWidget(checkbox, alignment=Qt.AlignRight | Qt.AlignVCenter)

        return card

    def _toggle_file_select(self, fname, checked):
        if checked:
            self.selected_files.add(fname)
        else:
            self.selected_files.discard(fname)

    def select_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择要上传的文件", "", "文件 (*.pdf *.docx *.xlsx *.xls *.jpg *.jpeg *.png)")
        if not files:
            return
        for f in files:
            try:
                shutil.copy(f, os.path.join(config.UPLOAD_FOLDER, os.path.basename(f)))
            except Exception as e:
                QMessageBox.warning(self, "文件拷贝失败", str(e))
        self.load_uploaded_list()

    def delete_selected_files(self):
        if not self.selected_files:
            QMessageBox.warning(self, "未选择", "请先选择要删除的文件")
            return

        reply = QMessageBox.question(
            self,
            "确认删除",
            f"确定要删除 {len(self.selected_files)} 个文件吗？",
            QMessageBox.Yes | QMessageBox.No
        )

        if reply == QMessageBox.Yes:
            for fname in self.selected_files:
                path = os.path.join(config.UPLOAD_FOLDER, fname)
                try:
                    os.remove(path)
                except Exception as e:
                    QMessageBox.warning(self, "删除失败", str(e))
            self.load_uploaded_list()

    def clear_all_database(self):
        """清空数据库所有内容"""
        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Warning)
        msg_box.setWindowTitle("⚠️ 确认清空数据库")
        msg_box.setText("确定要清空数据库所有内容吗？\n\n"
            "这将删除：\n"
            "• 所有简历解析数据\n"
            "• 所有文件处理记录\n"
            "• 所有隐私信息配置\n\n"
            "此操作不可恢复！")
        
        yes_btn = msg_box.addButton("是，清空", QMessageBox.YesRole)
        yes_btn.setStyleSheet("""
            QPushButton {
                background: #4c8df5;
                color: white;
                font-weight: 600;
                padding: 8px 16px;
                border-radius: 6px;
                min-width: 100px;
            }
            QPushButton:hover {
                background: #3a7cea;
            }
        """)
        
        no_btn = msg_box.addButton("取消", QMessageBox.NoRole)
        no_btn.setStyleSheet("""
            QPushButton {
                background: white;
                color: #333;
                font-weight: 600;
                padding: 8px 16px;
                border-radius: 6px;
                border: 1px solid #ccc;
                min-width: 100px;
            }
            QPushButton:hover {
                background: #f5f5f5;
            }
        """)
        
        msg_box.exec()
        
        if msg_box.clickedButton() == yes_btn:
            try:
                conn = db.get_connection()
                cursor = conn.cursor()
                cursor.execute("DELETE FROM dynamic_profile")
                cursor.execute("DELETE FROM processed_files")
                cursor.execute("DELETE FROM privacy_config")
                cursor.execute("DELETE FROM chat_messages")
                cursor.execute("DELETE FROM chat_sessions")
                conn.commit()
                conn.close()

                # ---- Wiki 集成：清空 Wiki 目录 ----
                import wiki_schema as _ws
                for d in [_ws.RAW_DIR, _ws.WIKI_DIR]:
                    if os.path.exists(d):
                        shutil.rmtree(d)
                        os.makedirs(d, exist_ok=True)
                # ---- Wiki 清空结束 ----

                self._append_parse_log(
                    f"[{datetime.now().strftime('%H:%M:%S')}] 🗑️ 数据库所有内容已清空"
                )
                self.status_data.setText("数据库已清空")
                QMessageBox.information(self, "清空成功", "数据库所有内容已清空！")
            except Exception as e:
                QMessageBox.critical(self, "清空失败", f"清空数据库时出错：\n{str(e)}")

    def start_parse(self):
        self.apply_ai_config()
        os.makedirs(config.UPLOAD_FOLDER, exist_ok=True)
        files = [f for f in os.listdir(config.UPLOAD_FOLDER) if not f.startswith(".")]
        
        if not files:
            QMessageBox.warning(self, "没有文件", "请先上传文件")
            return

        self.parse_button.setEnabled(False)
        self.progress_data.setValue(0)
        self.status_data.setText("后台开始解析...")
        self.parse_log.clear()

        def parse_task(thread, files):
            try:
                timestamp = datetime.now().strftime("%H:%M:%S")
                thread.log.emit(f"[{timestamp}] 开始解析，共 {len(files)} 个文件")
                
                profile = db.get_full_profile() or {}
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 加载数据库配置成功")
                
                total = len(files)
                for i, fname in enumerate(files):
                    timestamp = datetime.now().strftime("%H:%M:%S")
                    thread.log.emit(f"[{timestamp}] 处理文件 ({i+1}/{total}): {fname}")
                    
                    path = os.path.join(config.UPLOAD_FOLDER, fname)
                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 读取文件内容...")
                    with open(path, "rb") as f:
                        data = f.read()
                    
                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 计算文件哈希...")
                    f_hash = utils.get_file_hash(data)
                    
                    if db.is_file_processed(fname, f_hash):
                        thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 文件已处理过，跳过")
                        progress = int(((i + 1) / total) * 100)
                        thread.progress.emit(progress)
                        thread.message.emit(f"处理 {fname} ({i+1}/{total})")
                        continue
                    
                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 识别文件格式并提取内容...")
                    c_type, content = utils.read_file(fname, data)
                    
                    if content:
                        content_len = len(content) if isinstance(content, str) else sum(len(x) for x in content)
                        thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 内容提取成功，长度或数量 {content_len}")

                        thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 执行隐私信息过滤...")
                        # 使用数据库隐私配置
                        clean_text, privacy_used = utils.remove_privacy(content)
                        
                        if privacy_used:
                            thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 已过滤隐私字段: {', '.join(privacy_used.keys())}")
                        
                        thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 调用 AI 提取原始信息...")
                        raw_json = ai_core.extract_raw_info(clean_text)
                        
                        thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 合并优化履历数据...")
                        merged = ai_core.merge_and_evolve(json.dumps(profile, ensure_ascii=False), raw_json)
                        profile = utils.safe_json_load(merged)
                        
                        thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 保存履历到数据库...")
                        db.save_full_profile(profile)
                        db.record_file_hash(fname, f_hash)

                        # ---- Wiki 集成：摄入到知识库 ----
                        thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 将文件摄入到 Wiki 知识库...")
                        try:
                            wiki_engine.ingest_file(path)
                            thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] Wiki 摄入完成 ✓")
                        except Exception as wiki_err:
                            thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] Wiki 摄入警告: {wiki_err}")
                            # Wiki 失败不影响主流程
                        # ---- Wiki 集成结束 ----
                        thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 文件处理完成 ✓")
                    else:
                        thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 内容提取失败")
                    
                    progress = int(((i + 1) / total) * 100)
                    thread.progress.emit(progress)
                    thread.message.emit(f"处理 {fname} ({i+1}/{total})")
                
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 所有文件解析完成 ✓")
                thread.message.emit("解析完成")
            except Exception as e:
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 错误: {str(e)}")
                thread.message.emit(f"错误: {str(e)}")
                raise

        self.thread = WorkerThread(parse_task, files)
        self.thread.progress.connect(self.progress_data.setValue)
        self.thread.message.connect(self.status_data.setText)
        self.thread.log.connect(self._append_parse_log)
        self.thread.done.connect(self.parse_done)
        self.thread.start()

    def parse_done(self, ok, info):
        self.parse_button.setEnabled(True)
        if ok:
            self.progress_data.setValue(100)
            reply = QMessageBox.information(
                self, 
                "完成", 
                "资料解析完成！已保存到数据库。\n\n点击「是」进入简历预览，点击「否」继续处理文件",
                QMessageBox.Yes | QMessageBox.No
            )
            if reply == QMessageBox.Yes:
                self.tabs.setCurrentIndex(1)
        else:
            QMessageBox.critical(self, "出错", info)

    def _append_parse_log(self, log_line):
        self.parse_log.appendPlainText(log_line)
        self.parse_log.verticalScrollBar().setValue(self.parse_log.verticalScrollBar().maximum())

    def _append_word_log(self, log_line):
        self.word_log.appendPlainText(log_line)
        self.word_log.verticalScrollBar().setValue(self.word_log.verticalScrollBar().maximum())

    def load_profile(self):
        # ---- 从 Wiki Markdown 文件读取画像数据 ----
        profile = wiki_reader.read_profile_from_wiki()
        
        if not profile:
            # 如果 wiki 为空，回退到 SQLite
            try:
                sync_to_sqlite.sync()
            except Exception:
                pass
            profile = db.get_full_profile() or {}
        
        if not profile:
            self.clear_profile_cards()
            self.profile_status.setText("无数据（请先上传解析）")
            self.update_privacy_display()
            return

        self.profile_status.setText("已加载 (来自 Wiki)")
        self.refresh_profile_tree()
        self.refresh_profile_cards(profile)
        self.update_privacy_display()

    def save_profile(self):
        try:
            profile = db.get_full_profile() or {}
            for key, widget in getattr(self, 'card_edit_fields', {}).items():
                raw = widget.text() if isinstance(widget, QLineEdit) else widget.toPlainText()
                t = self.card_original_types.get(key, str)
                if t in (dict, list):
                    profile[key] = json.loads(raw)
                elif t == int:
                    profile[key] = int(raw)
                elif t == float:
                    profile[key] = float(raw)
                elif t == bool:
                    profile[key] = raw.lower() in ['true', '1', 'yes']
                else:
                    profile[key] = raw

            db.save_full_profile(profile)
            
            # ---- Wiki 反向同步：编辑内容也写到 wiki ----
            try:
                wiki_engine.write_profile_to_wiki(profile)
                self.profile_status.setText("已保存 (SQLite + Wiki)")
            except Exception:
                self.profile_status.setText("已保存 (仅 SQLite)")
            # ---- 反向同步结束 ----
            
            QMessageBox.information(self, "保存成功", "简历数据已保存到数据库和 Wiki")
            self.refresh_profile_tree()
        except Exception as e:
            QMessageBox.warning(self, "保存失败", str(e))

    def clear_profile_cards(self):
        layout = self.card_container.layout()
        while layout.count():
            child = layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

    def set_nested_profile_value(self, data, key_path, value):
        keys = key_path.split('.')
        current = data
        for part in keys[:-1]:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return False
        current[keys[-1]] = value
        return True

    def apply_card_edit(self, prefix):
        current_profile = db.get_full_profile() or {}

        updated = False
        for path, widget in self.card_edit_fields.items():
            if path == prefix or path.startswith(prefix + '.'):
                original_type = self.card_original_types.get(path, str)
                text = widget.text() if isinstance(widget, QLineEdit) else widget.toPlainText()
                try:
                    if original_type in [dict, list]:
                        new_value = json.loads(text)
                    elif original_type == int:
                        new_value = int(text)
                    elif original_type == float:
                        new_value = float(text)
                    elif original_type == bool:
                        new_value = text.lower() in ['true', '1', 'yes']
                    else:
                        new_value = text

                    if self.set_nested_profile_value(current_profile, path, new_value):
                        updated = True
                except Exception as e:
                    QMessageBox.warning(self, "更新失败", f"字段 {path} 转换错误: {e}")

        if updated:
            db.save_full_profile(current_profile)
            
            # ---- Wiki 反向同步 ----
            try:
                wiki_engine.write_profile_to_wiki(current_profile)
                self.profile_status.setText("卡片已同步 (SQLite + Wiki)")
            except Exception:
                self.profile_status.setText("卡片已同步 (仅 SQLite)")
            # ----
            
            self.refresh_profile_tree()
            self.refresh_profile_cards(current_profile)
            QMessageBox.information(self, "保存成功", f"{prefix} 数据已保存")
        else:
            QMessageBox.warning(self, "保存失败", "没有检测到可保存的数据")

    def refresh_profile_cards(self, profile):
        self.clear_profile_cards()
        self.card_edit_fields = {}
        self.card_original_types = {}

        if not profile or not isinstance(profile, dict):
            return

        col_count = 2
        grid_row = 0
        grid_col = 0

        self.card_layout.setVerticalSpacing(22)
        self.card_layout.setHorizontalSpacing(20)

        # 先分离元数据字段和主数据字段
        meta_items = {}
        main_items = {}
        for key, value in profile.items():
            if key in METADATA_KEYS:
                meta_items[key] = value
            else:
                main_items[key] = value

        # ===== 元数据标签栏（如果有） =====
        if meta_items:
            meta_bar = QFrame()
            meta_bar.setStyleSheet("QFrame { background: transparent; border: none; }")
            meta_layout = QHBoxLayout(meta_bar)
            meta_layout.setContentsMargins(0, 0, 0, 0)
            meta_layout.setSpacing(8)
            for key, value in meta_items.items():
                dname = _display_name(key)
                badge = _make_badge(f"{dname}: {value}", "#e8f4fd", "#3b82f6")
                meta_layout.addWidget(badge)
            meta_layout.addStretch()
            self.card_layout.addWidget(meta_bar, grid_row, grid_col, 1, col_count)
            grid_row += 1

        for key, value in main_items.items():
            dname = _display_name(key)
            gradient = _card_gradient(key)
            icon_char = _card_icon(key)

            card = QFrame()
            card.setFrameShape(QFrame.StyledPanel)
            card.setStyleSheet(f"""
                QFrame {{
                    background: white;
                    border: 1px solid #e2e6f0;
                    border-radius: 12px;
                }}
                QFrame:hover {{
                    border: 1px solid #c5cae0;
                }}
            """)
            card.setMinimumSize(360, 260)
            # 不设最大宽度，让卡片自适应列宽

            card_layout = QVBoxLayout(card)
            card_layout.setSpacing(10)
            card_layout.setContentsMargins(0, 0, 0, 0)

            # 渐变色顶栏（加高增强视觉冲击）
            title_bar = QFrame()
            title_bar.setFixedHeight(5)
            title_bar.setStyleSheet(f"""
                QFrame {{
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, {gradient});
                    border-radius: 2px;
                    border: none;
                }}
            """)
            card_layout.addWidget(title_bar)

            # 标题区域（图标 + 名称）
            title_row = QWidget()
            title_row.setStyleSheet("background: transparent;")
            title_row_layout = QHBoxLayout(title_row)
            title_row_layout.setContentsMargins(18, 14, 18, 0)
            title_row_layout.setSpacing(10)
            icon_label = QLabel(icon_char)
            icon_label.setStyleSheet("font-size: 20px; background: transparent;")
            title_row_layout.addWidget(icon_label)
            title_label = QLabel(dname)
            title_label.setStyleSheet("font-weight: 700; color: #2c3e6b; font-size: 16px; background: transparent;")
            title_row_layout.addWidget(title_label)
            title_row_layout.addStretch()
            card_layout.addWidget(title_row)

            # 分隔线
            divider = QFrame()
            divider.setFixedHeight(1)
            divider.setStyleSheet("QFrame { background: #edf0f7; border: none; margin: 0 16px; }")
            card_layout.addWidget(divider)

            # 内容区域
            content_widget = QWidget()
            content_widget.setStyleSheet("background: transparent;")
            content_layout = QVBoxLayout(content_widget)
            content_layout.setSpacing(10)
            content_layout.setContentsMargins(18, 10, 18, 10)

            def add_labeled_field(name, content, path, value_type):
                """添加一个带标签的编辑字段"""
                row_layout = QHBoxLayout()
                row_layout.setSpacing(10)
                label = QLabel(f"{name}：")
                label.setFixedWidth(90)
                label.setStyleSheet("font-weight: 600; color: #6b7a99; font-size: 12px; background: transparent;")
                row_layout.addWidget(label)

                if isinstance(content, str) and len(content) > 80:
                    edit_widget = QPlainTextEdit(content)
                    edit_widget.setMinimumHeight(60)
                    edit_widget.setMaximumHeight(120)
                else:
                    edit_widget = QLineEdit(str(content))
                    edit_widget.setMinimumHeight(34)

                edit_widget.setStyleSheet("""
                    QLineEdit, QPlainTextEdit {
                        border: 1px solid #e2e6f0;
                        border-radius: 6px;
                        padding: 4px 8px;
                        background: #fafbfe;
                        font-size: 12px;
                        color: #2c3e6b;
                    }
                """)
                row_layout.addWidget(edit_widget)
                self.card_edit_fields[path] = edit_widget
                self.card_original_types[path] = value_type
                content_layout.addLayout(row_layout)

            # ---- 根据值类型智能渲染 ----
            if isinstance(value, dict):
                # 检查是否嵌套了 dict（如审批意见）
                has_nested = any(isinstance(v, dict) for v in value.values())
                if has_nested:
                    # 嵌套 dict → 分组展示
                    for subk, subv in value.items():
                        dsubk = _display_name(f"{key}.{subk}") if f"{key}.{subk}" in FIELD_DISPLAY_NAMES else subk
                        if isinstance(subv, dict):
                            sub_frame = QFrame()
                            sub_frame.setStyleSheet("QFrame { background: #f8f9fc; border-radius: 8px; border: none; }")
                            sub_frame_layout = QVBoxLayout(sub_frame)
                            sub_frame_layout.setContentsMargins(10, 8, 10, 8)
                            sub_frame_layout.setSpacing(4)
                            sub_title2 = QLabel(f"📌 {dsubk}")
                            sub_title2.setStyleSheet("font-weight: 600; color: #667eea; font-size: 12px; background: transparent;")
                            sub_frame_layout.addWidget(sub_title2)
                            for k3, v3 in subv.items():
                                add_labeled_field(k3, str(v3), f"{key}.{subk}.{k3}", type(v3))
                            content_layout.addWidget(sub_frame)
                        else:
                            add_labeled_field(dsubk, str(subv), f"{key}.{subk}", type(subv))
                else:
                    # 普通 dict → 直接展示
                    for subk, subv in value.items():
                        add_labeled_field(subk, str(subv), f"{key}.{subk}", type(subv))

            elif isinstance(value, list):
                # 列表 → 条目式结构化展示
                if not value:
                    empty_label = QLabel("（无数据）")
                    empty_label.setStyleSheet("color: #aab0c8; font-size: 12px; font-style: italic; background: transparent;")
                    content_layout.addWidget(empty_label)
                else:
                    count_label = QLabel(f"共 {len(value)} 条")
                    count_label.setStyleSheet("color: #8a92b0; font-size: 11px; background: transparent; padding-bottom: 2px;")
                    content_layout.addWidget(count_label)

                    for i, item in enumerate(value, start=1):
                        if isinstance(item, dict):
                            item_frame = QFrame()
                            item_frame.setStyleSheet("""
                                QFrame {
                                    background: #f8f9fc;
                                    border: 1px solid #edf0f7;
                                    border-radius: 8px;
                                }
                            """)
                            item_layout = QVBoxLayout(item_frame)
                            item_layout.setContentsMargins(10, 8, 10, 8)
                            item_layout.setSpacing(4)

                            item_header = QLabel(f"#{i}  {item.get('姓名', '') or item.get('name', '') or f'条目{i}'}")
                            item_header.setStyleSheet("font-weight: 600; color: #667eea; font-size: 12px; background: transparent;")
                            item_layout.addWidget(item_header)

                            for subk, subv in item.items():
                                if subk in ('姓名', 'name'):
                                    continue  # 已在标题中
                                row_h = QHBoxLayout()
                                row_h.setSpacing(6)
                                sk_label = QLabel(f"{subk}：")
                                sk_label.setFixedWidth(70)
                                sk_label.setStyleSheet("color: #7a8aa8; font-size: 11px; background: transparent;")
                                row_h.addWidget(sk_label)
                                sv_label = QLabel(str(subv))
                                sv_label.setStyleSheet("color: #2c3e6b; font-size: 11px; background: transparent;")
                                sv_label.setWordWrap(True)
                                row_h.addWidget(sv_label, 1)
                                item_layout.addLayout(row_h)

                            content_layout.addWidget(item_frame)
                        else:
                            item_label = QLabel(f"  {i}. {item}")
                            item_label.setStyleSheet("color: #2c3e6b; font-size: 12px; background: transparent; padding: 2px 8px;")
                            content_layout.addWidget(item_label)

            else:
                # 纯文本 → 长文本可折叠
                text = str(value)
                if len(text) > 120:
                    # 截断显示 + 展开按钮
                    truncated = text[:100] + "..."
                    text_label = QLabel(truncated)
                    text_label.setWordWrap(True)
                    text_label.setStyleSheet("color: #2c3e6b; font-size: 12px; line-height: 1.5; background: transparent;")
                    content_layout.addWidget(text_label)

                    expand_btn = QPushButton("展开全文")
                    expand_btn.setCursor(Qt.PointingHandCursor)
                    expand_btn.setStyleSheet("""
                        QPushButton {
                            color: #667eea;
                            font-size: 11px;
                            font-weight: 600;
                            background: transparent;
                            border: none;
                            padding: 0;
                            text-align: left;
                        }
                        QPushButton:hover { color: #4a5a8a; }
                    """)
                    content_layout.addWidget(expand_btn)

                    # 保存原始文本的编辑框（隐藏）
                    full_edit = QPlainTextEdit(text)
                    full_edit.setVisible(False)
                    full_edit.setMinimumHeight(60)
                    full_edit.setMaximumHeight(150)
                    full_edit.setStyleSheet("""
                        QPlainTextEdit {
                            border: 1px solid #e2e6f0;
                            border-radius: 6px;
                            padding: 4px 8px;
                            background: #fafbfe;
                            font-size: 12px;
                            color: #2c3e6b;
                        }
                    """)
                    content_layout.addWidget(full_edit)
                    self.card_edit_fields[key] = full_edit
                    self.card_original_types[key] = type(value)

                    def make_toggle(lbl, edit, orig_text):
                        def toggle():
                            if edit.isVisible():
                                edit.setVisible(False)
                                lbl.setText(orig_text[:100] + "...")
                                lbl.setVisible(True)
                                expand_btn.setText("展开全文")
                            else:
                                lbl.setVisible(False)
                                edit.setVisible(True)
                                expand_btn.setText("收起")
                        return toggle

                    expand_btn.clicked.connect(make_toggle(text_label, full_edit, text))
                else:
                    content_layout.addWidget(QLabel(text))
                    # 也保存编辑能力
                    edit_widget = QLineEdit(text)
                    edit_widget.setMinimumHeight(34)
                    edit_widget.setStyleSheet("""
                        QLineEdit {
                            border: 1px solid #e2e6f0;
                            border-radius: 6px;
                            padding: 4px 8px;
                            background: #fafbfe;
                            font-size: 12px;
                            color: #2c3e6b;
                        }
                    """)
                    self.card_edit_fields[key] = edit_widget
                    self.card_original_types[key] = type(value)
                    content_layout.addWidget(edit_widget)

            # 卡片内部滚动区
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(content_widget)
            scroll.setMinimumHeight(100)
            scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
            card_layout.addWidget(scroll)

            # 操作按钮
            btn_row = QWidget()
            btn_row.setStyleSheet("background: transparent;")
            btn_row_layout = QHBoxLayout(btn_row)
            btn_row_layout.setContentsMargins(16, 4, 16, 12)
            btn_row_layout.setSpacing(8)

            apply_btn = QPushButton("💾 保存")
            apply_btn.setMinimumHeight(30)
            apply_btn.setStyleSheet("""
                QPushButton {
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #667eea, stop:1 #764ba2);
                    color: white;
                    font-weight: 600;
                    font-size: 11px;
                    border-radius: 6px;
                    padding: 4px 14px;
                }
                QPushButton:hover {
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5a72d4, stop:1 #6a3f96);
                }
            """)
            apply_btn.clicked.connect(lambda checked, p=key: self.apply_card_edit(p))
            btn_row_layout.addWidget(apply_btn)
            btn_row_layout.addStretch()
            card_layout.addWidget(btn_row)

            self.card_layout.addWidget(card, grid_row, grid_col)
            grid_col += 1
            if grid_col >= col_count:
                grid_col = 0
                grid_row += 1

        if grid_col > 0:
            while grid_col < col_count:
                placeholder = QWidget()
                self.card_layout.addWidget(placeholder, grid_row, grid_col)
                grid_col += 1

        self.card_layout.setRowStretch(grid_row + 1, 1)

    def export_profile(self):
        profile = wiki_reader.read_profile_from_wiki()
        if not profile:
            profile = db.get_full_profile() or {}
        filename, _ = QFileDialog.getSaveFileName(self, "导出JSON", "resume_profile.json", "JSON Files (*.json)")
        if filename:
            with open(filename, "w", encoding="utf-8") as f:
                f.write(json.dumps(profile, ensure_ascii=False, indent=2))
            QMessageBox.information(self, "导出成功", "已导出JSON文件")

    def refresh_profile_tree(self):
        # 从 Wiki 读取，回退到 SQLite
        profile = wiki_reader.read_profile_from_wiki()
        if not profile:
            profile = db.get_full_profile() or {}

        if not profile:
            self.lbl_name.setText("姓名: -")
            self.lbl_phone.setText("电话: -")
            self.lbl_email.setText("邮箱: -")
            self.lbl_title.setText("职位: -")
            self.clear_profile_cards()
            self.profile_status.setText("无数据")
            return

        self.lbl_name.setText(f"姓名: {profile.get('姓名', profile.get('basic_info', {}).get('姓名', '-'))}")
        self.lbl_phone.setText(f"电话: {profile.get('电话', profile.get('basic_info', {}).get('电话', '-'))}")
        self.lbl_email.setText(f"邮箱: {profile.get('邮箱', profile.get('basic_info', {}).get('邮箱', '-'))}")
        self.lbl_title.setText(f"职位: {profile.get('职位', profile.get('basic_info', {}).get('职位', '-'))}")
        self.profile_status.setText("数据已加载（来自 Wiki）")

        self.refresh_profile_cards(profile)

    def select_word_template(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择Word模板", "", "Word文档 (*.docx)")
        if not path:
            return
        self.template_path.setText(path)
        self.word_status.setText("已选择模板，准备提取表格")

        try:
            tables = word7.extract_logical_tables_from_docx(path)
        except Exception:
            tables = []
        self.preview_box.clear()
        for idx, data in enumerate(tables):
            self.preview_box.addItem(f"表格 {idx} (行{len(data)}, 列{len(data[0]) if data else 0})")

    def start_word_fill(self):
        template = self.template_path.text().strip()
        if not template or not os.path.exists(template):
            QMessageBox.warning(self, "模板未选择", "请选择有效的Word模板")
            return

        profile = db.get_full_profile()
        if not profile:
            QMessageBox.warning(self, "无简历数据", "请先完成资料上传解析后再填表")
            return

        self.start_fill_btn.setEnabled(False)
        self.save_word_btn.setEnabled(False)
        self.word_status.setText("后台开始 AI 填充...")
        self.word_progress.setValue(0)
        self.word_log.clear()

        def word_fill_task(thread):
            import time as time_module
            from concurrent.futures import ThreadPoolExecutor, as_completed
            import threading
            from docx import Document
            
            # 线程安全的日志锁
            log_lock = threading.Lock()
            
            try:
                task_start_time = time_module.time()
                timestamp = datetime.now().strftime("%H:%M:%S")
                thread.log.emit(f"[{timestamp}] {'='*60}")
                thread.log.emit(f"[{timestamp}] 开始 Word 填充任务（并行模式）")
                thread.log.emit(f"[{timestamp}] AI模型: {word7.MODEL}")
                thread.log.emit(f"[{timestamp}] AI接口: {word7.client.base_url if hasattr(word7.client, 'base_url') else '默认'}")
                thread.log.emit(f"[{timestamp}] 并行线程数: {word7.MAX_WORKERS}")
                thread.log.emit(f"[{timestamp}] {'='*60}")

                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 📄 加载模板文件...")
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] ✅ 简历数据已加载，共 {len(json.dumps(profile, ensure_ascii=False))} 字符")

                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 📊 提取模板中的表格...")
                doc = Document(template)
                logical_tables = word7.extract_logical_tables_from_docx(template)
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] ✅ 发现 {len(logical_tables)} 个表格")
                
                # 输出每个表格的详细信息
                for idx, tdata in enumerate(logical_tables):
                    rows = len(tdata)
                    cols = len(tdata[0]) if tdata else 0
                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}]    表格 {idx}: {rows}行 × {cols}列")

                completed_count = 0
                lock = threading.Lock()

                # 并行处理所有表格
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] {'='*60}")
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 🚀 开始并行处理表格...")
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] {'='*60}")
                
                def process_single_table(table_info):
                    """处理单个表格任务，在线程池中执行"""
                    table_id, logical_data, table_idx_display = table_info
                    table_start_time = time_module.time()
                    
                    try:
                        if table_id < len(doc.tables):
                            table_obj = doc.tables[table_id]
                            word7.process_table(table_obj, table_id, logical_data, profile)
                        else:
                            raise IndexError(f"表格索引越界: table_id={table_id}, doc.tables={len(doc.tables)}")
                        
                        elapsed = time_module.time() - table_start_time
                        
                        with lock:
                            thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] ✅ {table_idx_display} 完成 (耗时: {elapsed:.2f}秒)")
                        
                        return (table_idx_display, True, elapsed, None)
                        
                    except Exception as e:
                        elapsed = time_module.time() - table_start_time
                        with lock:
                            thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] ❌ {table_idx_display} 失败: {str(e)}")
                        return (table_idx_display, False, elapsed, str(e))

                # 收集所有需要处理的任务（按表级并行）
                all_tasks = []
                for i, tdata in enumerate(logical_tables):
                    all_tasks.append((i, tdata, f"表格 {i+1}"))
                
                total_tasks = len(all_tasks)
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 📊 总共 {total_tasks} 个处理任务")

                # 使用线程池并行处理所有任务
                with ThreadPoolExecutor(max_workers=word7.MAX_WORKERS) as executor:
                    # 提交所有任务
                    future_to_task = {
                        executor.submit(process_single_table, task_info): task_info
                        for task_info in all_tasks
                    }
                    
                    completed_count = 0
                    
                    # 等待完成
                    for future in as_completed(future_to_task):
                        task_info = future_to_task[future]
                        try:
                            task_display, success, elapsed, error = future.result()
                            with lock:
                                completed_count += 1
                                
                                if not success:
                                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] ⚠️ {task_display} 处理失败: {error}")
                                
                                # 更新进度
                                progress = int((completed_count / total_tasks) * 100)
                                thread.progress.emit(progress)
                                thread.message.emit(f"已填充 {completed_count}/{total_tasks} 个任务")
                                
                                # 全部完成时输出统计
                                if completed_count == total_tasks:
                                    total_elapsed = time_module.time() - task_start_time
                                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] {'='*60}")
                                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 🎉 所有表格处理完成！")
                                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 📊 总任务数: {total_tasks}")
                                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 📊 总耗时: {total_elapsed:.2f}秒 ({total_elapsed/60:.2f}分钟)")
                                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 📊 平均每任务: {total_elapsed/total_tasks:.2f}秒")
                                    thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] {'='*60}")
                                    
                        except Exception as e:
                            with lock:
                                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] ❌ 任务发生异常: {str(e)}")

                temp_out = os.path.join(config.OUTPUT_FOLDER, "filled_output.docx")
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 💾 保存填充后的文档...")
                doc.save(temp_out)
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 文档保存成功: {temp_out}")
                
                thread.message.emit(f"完成: AI填充已完成，文件保存至 {temp_out}")
                self.filled_doc = temp_out
                thread.log.emit(f"[{datetime.now().strftime('%H:%M:%S')}] 所有表格填充完成 ✓")
                
            except Exception as e:
                timestamp = datetime.now().strftime("%H:%M:%S")
                thread.log.emit(f"[{timestamp}] 错误: {str(e)}")
                thread.message.emit(f"错误: {str(e)}")
                raise

        self.thread = WorkerThread(word_fill_task)
        self.thread.progress.connect(self.word_progress.setValue)
        self.thread.message.connect(self.word_status.setText)
        self.thread.log.connect(self._append_word_log)
        self.thread.done.connect(self.word_fill_done)
        self.thread.start()

    def word_fill_done(self, ok, info):
        self.start_fill_btn.setEnabled(True)
        if ok:
            self.word_progress.setValue(100)
            self.save_word_btn.setEnabled(True)
            
            # 检查是否有隐私配置
            privacy_config = db.get_privacy_config()
            privacy_with_values = []
            if privacy_config:
                for item in privacy_config:
                    if item.get('field_value', ''):
                        privacy_with_values.append({
                            'name': item['field_name'],
                            'value': item['field_value']
                        })
            
            if privacy_with_values:
                # 有隐私信息，询问是否替换
                message = "AI填充已完成！\n\n"
                message += "检测到您配置了以下隐私信息：\n"
                for item in privacy_with_values:
                    message += f"• {item['name']}: {item['value']}\n"
                message += "\n是否将这些隐私信息替换到Word文档中的【字段名】占位符？\n"
                message += "点击「是」替换为真实值，点击「否」保留占位符。"
                
                reply = QMessageBox.question(
                    self,
                    "🔒 隐私信息替换",
                    message,
                    QMessageBox.Yes | QMessageBox.No
                )
                
                if reply == QMessageBox.Yes:
                    # 用户选择替换隐私信息
                    try:
                        self._replace_privacy_in_word(privacy_with_values)
                        self.save_word_btn.setEnabled(True)
                        reply2 = QMessageBox.information(
                            self,
                            "保存文件",
                            "隐私信息已替换！\n\n点击「是」立即保存文件，点击「否」稍后保存",
                            QMessageBox.Yes | QMessageBox.No
                        )
                        if reply2 == QMessageBox.Yes:
                            self.save_filled_word()
                    except Exception as e:
                        import traceback
                        QMessageBox.critical(
                            self,
                            "替换失败",
                            f"替换隐私信息失败：{str(e)}\n\n{traceback.format_exc()}\n\n"
                            f"将继续保存包含占位符的文档。"
                        )
                        reply2 = QMessageBox.information(
                            self,
                            "保存文件",
                            "点击「是」立即保存文件，点击「否」稍后保存",
                            QMessageBox.Yes | QMessageBox.No
                        )
                        if reply2 == QMessageBox.Yes:
                            self.save_filled_word()
                else:
                    # 用户选择保留占位符
                    reply2 = QMessageBox.information(
                        self,
                        "保存文件",
                        "已保留占位符，未替换隐私信息。\n\n"
                        "点击「是」立即保存文件，点击「否」稍后保存",
                        QMessageBox.Yes | QMessageBox.No
                    )
                    if reply2 == QMessageBox.Yes:
                        self.save_filled_word()
            else:
                # 没有隐私信息配置，直接询问保存
                reply = QMessageBox.information(
                    self,
                    "完成",
                    f"{info}\n\n点击「是」立即保存文件，点击「否」稍后保存",
                    QMessageBox.Yes | QMessageBox.No
                )
                if reply == QMessageBox.Yes:
                    self.save_filled_word()
        else:
            QMessageBox.critical(self, "填充失败", info)

    def _replace_privacy_in_word(self, privacy_list):
        """在Word文档中替换隐私占位符为真实值"""
        from docx import Document
        
        if not hasattr(self, 'filled_doc') or not self.filled_doc or not os.path.exists(self.filled_doc):
            raise FileNotFoundError("未找到填充后的Word文档")
        
        # 打开文档
        doc = Document(self.filled_doc)
        
        # 替换段落中的文本
        for paragraph in doc.paragraphs:
            for item in privacy_list:
                placeholder = f"【{item['name']}】"
                if placeholder in paragraph.text:
                    paragraph.text = paragraph.text.replace(placeholder, item['value'])
        
        # 替换表格中的文本
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        for item in privacy_list:
                            placeholder = f"【{item['name']}】"
                            if placeholder in paragraph.text:
                                paragraph.text = paragraph.text.replace(placeholder, item['value'])
        
        # 保存修改后的文档
        doc.save(self.filled_doc)


    def save_filled_word(self):
        if not hasattr(self, 'filled_doc') or not self.filled_doc or not os.path.exists(self.filled_doc):
            QMessageBox.warning(self, "无文件", "当前没有填充文件，请先完成AI填充")
            return
        
        default_name = f"filled_resume_{datetime.now().strftime('%Y%m%d_%H%M%S')}.docx"
        path, _ = QFileDialog.getSaveFileName(
            self, 
            "保存填充文件", 
            default_name, 
            "Word文档 (*.docx)"
        )
        
        if path:
            try:
                shutil.copy(self.filled_doc, path)
                reply = QMessageBox.information(
                    self, 
                    "保存成功", 
                    f"已保存至: {path}\n\n点击「是」打开文件夹，点击「否」关闭",
                    QMessageBox.Yes | QMessageBox.No
                )
                if reply == QMessageBox.Yes:
                    import subprocess
                    folder = os.path.dirname(path)
                    if os.path.exists(folder):
                        subprocess.Popen(["open", folder])
            except Exception as e:
                QMessageBox.critical(self, "保存失败", f"保存文件时出错: {str(e)}")


if __name__ == '__main__':
    app = QApplication(sys.argv)
    window = DesktopResumeApp()
    window.show()
    sys.exit(app.exec())
