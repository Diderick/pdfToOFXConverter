import sys
import re
from datetime import datetime
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QPushButton, QVBoxLayout,
    QWidget, QFileDialog, QMessageBox, QLabel, QTextEdit
)
from PyQt5.QtCore import Qt

# -----------------------------
# OFX Generation Functions
# -----------------------------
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

    transactions_xml = ""
    for i, tr in enumerate(transactions):
        trntype = "DEBIT" if tr['amount'] < 0 else "CREDIT"
        dtposted = tr['date'].strftime("%Y%m%d120000")
        trnamt = f"{tr['amount']:.2f}"
        fitid = f"{tr['date'].strftime('%Y%m%d')}-{i:04d}"
        name = tr['description'][:32]  # OFX limit
        memo = tr['description']

        transactions_xml += stmttrn_template.format(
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
      <STATUS>
        <CODE>0
        <SEVERITY>INFO
      </STATUS>
      <DTSERVER>{datetime.now().strftime("%Y%m%d%H%M%S")}
      <LANGUAGE>ENG
    </SONRS>
  </SIGNONMSGSRSV1>

  <BANKMSGSRSV1>
    <STMTTRNRS>
      <TRNUID>1
      <STATUS>
        <CODE>0
        <SEVERITY>INFO
      </STATUS>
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
          {transactions_xml}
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


# -----------------------------
# Parser for Standard Bank Statement
# -----------------------------
def parse_bank_statement(text):
    lines = text.split('\n')
    transactions = []
    current_date = None
    balance = None

    # Regex patterns
    date_pat = re.compile(r'^(\d{8})\s+')  # Date at start
    entry_pat = re.compile(
        r'^\s*\d*\s+(.+?)\s+([0-9.,]+)?\s+(-?[0-9.,]+)?\s+(-?[0-9.,]+)?\s+(\d{8})\s+(-?[0-9.,]+)$'
    )

    start_balance = None
    start_date = None
    end_date = None
    end_balance = None

    for line in lines:
        line = line.strip()
        if not line:
            continue

        # Look for balance brought forward
        if 'BALANCE BROUGHT FORWARD' in line and start_balance is None:
            m = re.search(r'(-?[\d,]+\.\d{2})', line)
            if m:
                start_balance = float(m.group(1).replace(',', ''))
                date_match = re.search(r'(\d{8})', line)
                if date_match:
                    start_date = datetime.strptime(date_match.group(1), '%Y%m%d')

        # Match transaction lines
        match = entry_pat.match(line.replace('##', ''))  # Remove service fee markers
        if match:
            desc = match.group(1).strip()
            service_fee = match.group(2)
            debit = match.group(3)
            credit = match.group(4)
            date_str = match.group(5)
            balance_str = match.group(6)

            try:
                current_date = datetime.strptime(date_str, '%Y%m%d')
                balance = float(balance_str.replace(',', ''))

                if start_date is None:
                    start_date = current_date
                end_date = current_date
                end_balance = balance

                # Determine amount
                amount = 0.0
                if debit and debit.strip() and debit.strip() != '-':
                    amount = -float(debit.replace(',', ''))
                elif credit and credit.strip():
                    amount = float(credit.replace(',', ''))

                if abs(amount) > 0:
                    transactions.append({
                        'date': current_date,
                        'description': desc[:100],  # Truncate if needed
                        'amount': amount
                    })
            except Exception as e:
                print(f"Error parsing line: {line} -> {e}")
                continue

    return transactions, start_date, end_date, end_balance


# -----------------------------
# PyQt5 GUI Application
# -----------------------------
class OFXConverterApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Standard Bank → OFX Converter (Pastel Compatible)")
        self.setGeometry(100, 100, 800, 600)

        # Widgets
        self.layout = QVBoxLayout()

        self.label = QLabel("Load the extracted text from FNM BULK LOGISTICS statement.")
        self.layout.addWidget(self.label)

        self.text_edit = QTextEdit()
        self.layout.addWidget(self.text_edit)

        self.load_btn = QPushButton("Load Text File")
        self.load_btn.clicked.connect(self.load_file)
        self.layout.addWidget(self.load_btn)

        self.convert_btn = QPushButton("Convert to OFX")
        self.convert_btn.clicked.connect(self.convert_to_ofx)
        self.layout.addWidget(self.convert_btn)

        self.status_label = QLabel("")
        self.layout.addWidget(self.status_label)

        container = QWidget()
        container.setLayout(self.layout)
        self.setCentralWidget(container)

        self.raw_text = ""

    def load_file(self):
        file_path, _ = QFileDialog.getOpenFileName(self, "Open Text File", "", "Text Files (*.txt);;All Files (*)")
        if file_path:
            with open(file_path, 'r', encoding='utf-8') as f:
                self.raw_text = f.read()
            self.text_edit.setPlainText(self.raw_text)
            self.status_label.setText(f"Loaded: {file_path}")

    def convert_to_ofx(self):
        if not self.raw_text:
            QMessageBox.warning(self, "Error", "No text loaded!")
            return

        try:
            transactions, start_date, end_date, end_balance = parse_bank_statement(self.raw_text)

            if not transactions:
                QMessageBox.warning(self, "Error", "No transactions found!")
                return

            # Hardcoded account details (from document)
            account_id = "0000421343060"
            bank_id = "632005"  # Standard Bank South Africa

            ofx_content = generate_ofx(
                transactions=transactions,
                account_id=account_id,
                bank_id=bank_id,
                start_date=start_date or datetime(2025, 9, 1),
                end_date=end_date or datetime(2025, 9, 30),
                ending_balance=end_balance or 0.0
            )

            save_path, _ = QFileDialog.getSaveFileName(
                self, "Save OFX File", "FNM_Bulk_Logistics_Sept2025.ofx", "OFX Files (*.ofx)"
            )
            if save_path:
                with open(save_path, 'w', encoding='utf-8') as f:
                    f.write(ofx_content)
                self.status_label.setText(f"OFX saved: {save_path}")
                QMessageBox.information(self, "Success", f"OFX file created!\n{len(transactions)} transactions.")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Conversion failed:\n{str(e)}")


# -----------------------------
# Main Entry
# -----------------------------
if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = OFXConverterApp()
    window.show()
    sys.exit(app.exec_())