#!/usr/bin/env python3
"""
embed_data.py - latest_analysis.json dosyasını tek kaynak web/index.html üzerinden
public/index.html ve index.html ile birebir senkronize ederek gömer.
Böylece 3 HTML dosyası arasında şablon sapması fiziksel olarak imkânsız hale gelir
ve tarayıcı 0 milisaniyede tüm portföy/analiz verilerini gösterir.
"""

import os
import re
import json

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if os.path.dirname(os.path.abspath(__file__)).endswith("core") else os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "data", "latest_analysis.json")

def embed():
    if not os.path.exists(DATA_FILE):
        print("data/latest_analysis.json bulunamadi.")
        return

    with open(DATA_FILE, "r", encoding="utf-8") as f:
        json_str = f.read().strip()

    # JSON geçerlilik testi
    json.loads(json_str)

    source_html = os.path.join(BASE_DIR, "web", "index.html")
    if not os.path.exists(source_html):
        print("web/index.html bulunamadi.")
        return

    with open(source_html, "r", encoding="utf-8") as f:
        base_content = f.read()

    pattern = re.compile(r'(<script id="embedded-analysis-data" type="application/json">)([\s\S]*?)(</script>)')

    if pattern.search(base_content):
        synced_content = pattern.sub(lambda m: f'{m.group(1)}\n{json_str}\n{m.group(3)}', base_content)
    else:
        replacement = f'\n  <script id="embedded-analysis-data" type="application/json">\n{json_str}\n  </script>\n</body>'
        synced_content = base_content.replace('</body>', replacement)

    targets = [
        source_html,
        os.path.join(BASE_DIR, "public", "index.html"),
        os.path.join(BASE_DIR, "index.html")
    ]

    for h_path in targets:
        parent = os.path.dirname(h_path)
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        with open(h_path, "w", encoding="utf-8") as f:
            f.write(synced_content)
        print(f"[OK] {os.path.relpath(h_path, BASE_DIR)} senkronize edildi ({len(synced_content)} karakter).")

if __name__ == "__main__":
    embed()
