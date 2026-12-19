"""Minimal smoke test for the Byblos CRM package."""
import importlib

# Pflicht (requirements.txt) – fehlt eins, startet app.py nicht
REQUIRED = [
    'streamlit', 'pandas', 'reportlab', 'openpyxl', 'sklearn',
    'pdfplumber', 'PIL', 'qrcode', 'cryptography', 'psutil',
]
# Optional (pip install byblos-crm[ocr]) – app.py läuft ohne, nur OCR fehlt
OPTIONAL = ['pytesseract', 'pdf2image']

for name in REQUIRED:
    importlib.import_module(name)
    print('[OK]', name)

for name in OPTIONAL:
    try:
        importlib.import_module(name)
        print('[OK]', name)
    except ImportError:
        print('[OPTIONAL FEHLT]', name)

print('All import checks passed.')
