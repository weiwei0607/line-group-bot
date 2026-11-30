"""寫入 Google Sheets 前，把使用者文字轉成不會被當成公式或數字的儲存格值。

Sheets 的 valueInputOption=USER_ENTERED 會把「=…」當公式、把「0912…」轉成數字。
在前面加單引號，Sheets 會存成純文字並把引號拿掉。
"""

_FORMULA_PREFIXES = ("=", "+", "-", "@")


def safe_cell(value):
    """回傳可安全用 USER_ENTERED 寫入的值。非字串原樣回傳。"""
    if not isinstance(value, str) or not value:
        return value
    if value.startswith("'"):
        return "'" + value
    if value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    stripped = value.strip()
    # 純數字（含前導 0、小數、分數樣式）會被轉成數值或日期
    if stripped and stripped[0].isdigit() and all(c.isdigit() or c in "./-: " for c in stripped):
        return "'" + value
    return value
