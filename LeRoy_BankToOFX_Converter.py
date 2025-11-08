import sys
import re
import os
import hashlib
import csv
from datetime import datetime
from pathlib import Path
import pdfplumber

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QPushButton, QVBoxLayout, QHBoxLayout,
    QWidget, QFileDialog, QMessageBox, QLabel, QTextEdit, QProgressBar
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QFont, QPixmap


# =============================
# FITID Generator
# =============================
def generate_fitid(date_str, index, desc):
    seed = f"{date_str}{index:04d}{desc[:50]}"
    return hashlib.md5(seed.encode('utf-8')).hexdigest().upper()


# =============================
# Detect Transaction Type
# =============================
def detect_trntype(description, amount):
    desc = description.lower()
    if "fee" in desc or "charge" in desc:
        return "FEE"
    elif "interest" in desc or "int" in desc:
        return "INT"
    elif "transfer" in desc or "xfer" in desc:
        return "XFER"
    elif amount < 0:
        return "PAYMENT"
    elif amount > 0:
        return "CREDIT"
    else:
        return "OTHER"


# =============================
# OFX Generator – Pastel Ready
# =============================
def generate_ofx(transactions, account_id, bank_id, start_date, end_date, ending_balance):
    ofx_header = """OFXHEADER:100
DATA:OFXSGML
VERSION:102
SECURITY:NONE
ENCODING:USASCII
CHARSET:1252
COMPRESSION:NONE
OLDFILEUID:NONE
NEWFILEUID:NONE
"""

    stmttrn_template = """<STMTTRN>
<TRNTYPE>{trntype}
<DTPOSTED>{dtposted}
<TRNAMT>{trnamt}
<FITID>{fitid}
<NAME>{name}
<MEMO>{memo}
</STMTTRN>
"""

    xml = ""
    for i, tr in enumerate(transactions):
        trntype = detect_trntype(tr.get("description",""), tr["amount"])
        dtposted = tr["date"].strftime("%Y%m%d120000")
        trnamt = f"{tr['amount']:.2f}"
        fitid = generate_fitid(tr["date"].strftime("%Y%m%d"), i, tr.get("description", ""))
        name = account_id
        memo = f"{tr['date'].strftime('%d/%m/%Y')} {tr.get('description','')[:120]}".strip()

        xml += stmttrn_template.format(
            trntype=trntype,
            dtposted=dtposted,
            trnamt=trnamt,
            fitid=fitid,
            name=name,
            memo=memo
        )

    ofx_body = f"""<OFX>
<SIGNONMSGSRSV1>
<SONRS>
<STATUS><CODE>0</CODE><SEVERITY>INFO</SEVERITY></STATUS>
<DTSERVER>{datetime.now().strftime("%Y%m%d%H%M%S")}.000[+2.00]
<LANGUAGE>ENG
</SONRS>
</SIGNONMSGSRSV1>
<BANKMSGSRSV1>
<STMTTRNRS>
<TRNUID>0
<STATUS><CODE>0</CODE><SEVERITY>INFO</SEVERITY></STATUS>
<STMTRS>
<CURDEF>ZAR
<BANKACCTFROM>
<BANKID>{bank_id}
<ACCTID>{account_id}
<ACCTTYPE>CHECKING
</BANKACCTFROM>
<BANKTRANLIST>
<DTSTART>{start_date.strftime("%Y%m%d120000")}
<DTEND>{end_date.strftime("%Y%m%d120000")}
{xml}
</BANKTRANLIST>
<LEDGERBAL>
<BALAMT>{ending_balance:.2f}
<DTASOF>{end_date.strftime("%Y%m%d120000")}
</LEDGERBAL>
</STMTRS>
</STMTTRNRS>
</BANKMSGSRSV1>
</OFX>
"""
    return ofx_header + ofx_body


# =============================
# PDF Parser – Standard Bank
# =============================
def parse_bank_pdf(pdf_path):
    transactions = []
    start_date = end_date = None
    end_balance = 0.0
    account_id = "UNKNOWN"
    bank_id = "632005"

    with pdfplumber.open(pdf_path) as pdf:
        full_text = ""
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                full_text += text + "\n"

    # Extract account number
    m = re.search(r"Account\s+(\d+)", full_text, re.I)
    if m:
        account_id = m.group(1)

    lines = [l.strip() for l in full_text.splitlines() if l.strip()]

    # Remove headers/footers
    skip_keywords = ["Standard Bank", "Page", "Service Fee", "Debit", "Credit", "Balance",
                     "BALANCE BROUGHT FORWARD", "END OF REPORT", "DATE"]
    cleaned_lines = [l for l in lines if not any(h in l for h in skip_keywords)]

    current_desc = []
    previous_balance = None

    for line in cleaned_lines:
        # Detect date + balance pattern
        m = re.search(r"(\d{8})\s+(-?[\d,]+\.\d{2})", line)
        if m:
            date_str, bal_str = m.groups()
            try:
                date_obj = datetime.strptime(date_str, "%Y%m%d")
                balance = float(bal_str.replace(",", ""))
            except:
                continue

            if previous_balance is None:
                amount = 0.0  # Balance Brought Forward
            else:
                amount = round(balance - previous_balance, 2)

            previous_balance = balance

            description = " ".join(current_desc).strip() or "No description"

            transactions.append({
                "date": date_obj,
                "description": description,
                "amount": amount
            })

            if start_date is None or date_obj < start_date:
                start_date = date_obj
            if end_date is None or date_obj > end_date:
                end_date = date_obj
            end_balance = balance

            current_desc = []
        else:
            # Multi-line description
            current_desc.append(line.strip())

    if not transactions:
        raise ValueError("No valid transactions parsed. Check PDF format.")

    # Add Balance Brought Forward at the start
    transactions.insert(0, {
        "date": transactions[0]["date"],
        "description": "Balance Brought Forward",
        "amount": 0.0
    })
    # Add Closing Balance at the end
    transactions.append({
        "date": transactions[-1]["date"],
        "description": "Closing Balance",
        "amount": end_balance
    })

    return transactions, account_id, bank_id, start_date, end_date, end_balance


# =============================
# Worker Thread
# =============================
class ConverterThread(QThread):
    progress = pyqtSignal(str)
    finished = pyqtSignal(str, str)
    csv_ready = pyqtSignal(list, str)
    error = pyqtSignal(str)

    def __init__(self, pdf_path, export_csv=False):
        super().__init__()
        self.pdf_path = pdf_path
        self.export_csv = export_csv

    def run(self):
        try:
            self.progress.emit("Parsing all pages...")
            trans, acct, bank, sdate, edate, ebal = parse_bank_pdf(self.pdf_path)

            payments = sum(1 for t in trans if t["amount"] < 0)
            credits = sum(1 for t in trans if t["amount"] > 0)
            self.progress.emit(f"Found {len(trans)} transactions: {payments} PAYMENT, {credits} CREDIT")

            if self.export_csv:
                default_name = f"{acct}_{sdate.strftime('%b%Y')}_Transactions.csv"
                save_path = os.path.join(os.path.dirname(self.pdf_path), default_name)
                self.csv_ready.emit(trans, save_path)
                return

            ofx = generate_ofx(trans, acct, bank, sdate, edate, ebal)
            default_name = f"{acct}_{sdate.strftime('%b%Y')}_Pastel.ofx"
            save_path = os.path.join(os.path.dirname(self.pdf_path), default_name)
            self.finished.emit(ofx, save_path)

        except Exception as e:
            import traceback
            self.error.emit(f"Error: {str(e)}\n{traceback.format_exc()}")


# =============================
# GUI
# =============================
class LeRoyOFXConverter(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Le Roy Software – Standard Bank → Pastel OFX")
        self.setGeometry(100, 100, 900, 740)
        self.setStyleSheet("""
            QMainWindow { background-color: #f8f9fa; }
            QPushButton { background-color: #007bff; color: white; padding: 10px; border-radius: 5px; font-weight: bold; }
            QPushButton:hover { background-color: #0056b3; }
            QPushButton#csvBtn { background-color: #28a745; }
            QTextEdit { border: 1px solid #ced4da; border-radius: 5px; padding: 8px; font-family: Consolas; }
        """)
        self.thread = None
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout()
        layout.setSpacing(15)
        layout.setContentsMargins(20, 20, 20, 20)

        # Header
        header = QHBoxLayout()
        logo = QLabel()
        try:
            logo_path = Path(__file__).parent / "leroy_logo.jpg"
            if logo_path.exists():
                pixmap = QPixmap(str(logo_path)).scaled(100, 100, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                logo.setPixmap(pixmap)
        except: pass
        header.addWidget(logo)

        title = QLabel("Le Roy Software (Pty) Ltd")
        title.setFont(QFont("Arial", 16, QFont.Bold))
        title.setStyleSheet("color: #007bff;")
        header.addWidget(title)
        header.addStretch()
        layout.addLayout(header)

        subtitle = QLabel("Standard Bank → Pastel OFX (All Pages & Formats)")
        subtitle.setAlignment(Qt.AlignCenter)
        layout.addWidget(subtitle)

        version = QLabel("Version 21.0 | © 2025 Le Roy Software")
        version.setAlignment(Qt.AlignCenter)
        version.setStyleSheet("color: #6c757d; font-size: 9pt;")
        layout.addWidget(version)

        layout.addWidget(QLabel("<hr>"))

        # File
        file_layout = QHBoxLayout()
        self.file_label = QLabel("No file selected")
        file_layout.addWidget(self.file_label)
        browse_btn = QPushButton("Browse PDF")
        browse_btn.clicked.connect(self.browse_pdf)
        file_layout.addWidget(browse_btn)
        layout.addLayout(file_layout)

        # Preview
        layout.addWidget(QLabel("Preview:"))
        self.preview = QTextEdit()
        self.preview.setMaximumHeight(160)
        self.preview.setReadOnly(True)
        layout.addWidget(self.preview)

        # Progress
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        self.status = QLabel("")
        self.status.setStyleSheet("color: #28a745;")
        layout.addWidget(self.status)

        # Buttons
        btn_layout = QHBoxLayout()
        self.convert_btn = QPushButton("Convert to Pastel OFX")
        self.convert_btn.setEnabled(False)
        self.convert_btn.clicked.connect(lambda: self.start_conversion(False))
        btn_layout.addWidget(self.convert_btn)

        self.csv_btn = QPushButton("Export to CSV")
        self.csv_btn.setEnabled(False)
        self.csv_btn.setObjectName("csvBtn")
        self.csv_btn.clicked.connect(lambda: self.start_conversion(True))
        btn_layout.addWidget(self.csv_btn)
        layout.addLayout(btn_layout)

        # Footer
        footer = QLabel("support@leroysoftware.co.za | +27 11 234 5678")
        footer.setAlignment(Qt.AlignCenter)
        footer.setStyleSheet("color: #6c757d; font-size: 8pt;")
        layout.addWidget(footer)

        container = QWidget()
        container.setLayout(layout)
        self.setCentralWidget(container)

    def browse_pdf(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select Standard Bank PDF", "", "PDF Files (*.pdf)")
        if path:
            self.file_path = path
            self.file_label.setText(os.path.basename(path))
            self.convert_btn.setEnabled(True)
            self.csv_btn.setEnabled(True)
            self.status.setText("")
            try:
                with pdfplumber.open(path) as pdf:
                    text = "\n".join([page.extract_text() or "" for page in pdf.pages[:2]])
                    self.preview.setPlainText(text[:800] + ("\n..." if len(text) > 800 else ""))
            except Exception as e:
                self.preview.setPlainText(f"Preview failed: {e}")

    def start_conversion(self, export_csv):
        self.convert_btn.setEnabled(False)
        self.csv_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.status.setText("Parsing all pages...")

        self.thread = ConverterThread(self.file_path, export_csv=export_csv)
        self.thread.progress.connect(self.status.setText)
        self.thread.finished.connect(self.on_ofx_done)
        self.thread.csv_ready.connect(self.on_csv_done)
        self.thread.error.connect(self.on_error)
        self.thread.start()

    def on_ofx_done(self, ofx, default_path):
        save_path, _ = QFileDialog.getSaveFileName(self, "Save Pastel OFX", default_path, "OFX Files (*.ofx)")
        if save_path:
            with open(save_path, 'w', encoding='utf-8') as f:
                f.write(ofx)
            QMessageBox.information(self, "Success",
                f"<b>Pastel OFX Created!</b><br><br>"
                f"File: <b>{os.path.basename(save_path)}</b><br>"
                f"<b>All pages parsed</b> with <b>full descriptions</b><br><br>"
                f"<i>Le Roy Software (Pty) Ltd</i>")
        self.finish()

    def on_csv_done(self, transactions, default_path):
        save_path, _ = QFileDialog.getSaveFileName(self, "Save CSV", default_path, "CSV Files (*.csv)")
        if save_path:
            with open(save_path, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow(["Date", "Account", "Name", "Reference", "Description", "Tax", "Amount"])
                for i, t in enumerate(transactions):
                    fitid = generate_fitid(t["date"].strftime("%Y%m%d"), i, t["description"])
                    writer.writerow([
                        t["date"].strftime("%Y-%m-%d"),
                        "UNKNOWN",
                        "Standard Bank",
                        fitid,
                        t["description"],
                        "",
                        f"{t['amount']:.2f}"
                    ])
            QMessageBox.information(self, "Success", f"CSV exported: {os.path.basename(save_path)}")
        self.finish()

    def on_error(self, msg):
        QMessageBox.critical(self, "Error", msg)
        self.finish()

    def finish(self):
        self.progress.setVisible(False)
        self.convert_btn.setEnabled(True)
        self.csv_btn.setEnabled(True)


# =============================
# Run
# =============================
if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationName("Le Roy Bank to Pastel")
    window = LeRoyOFXConverter()
    window.show()
    sys.exit(app.exec_())
