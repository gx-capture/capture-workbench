"""Fictional sentences for the page orientation pages. No digits: numbers are drawn per page."""

SENTENCES = {
    "zh-Hant": (
        "雙方同意以書面為之，口頭約定不生效力。",
        "承租人應於期滿前三個月通知出租人是否續約。",
        "會議由主任委員召集，並指定專人製作紀錄。",
        "本件標的物經點交後，風險由買受人負擔。",
        "當事人如有異議，應於收受通知後提出說明。",
        "倉庫鑰匙由管理員保管，借用時須登記姓名。",
        "申請人檢附之文件不全者，得限期命其補正。",
        "貨物於運送途中受潮，外箱已有明顯破損。",
        "證人表示當日傍晚曾在巷口看見該輛貨車。",
        "住戶大會決議更換電梯，費用由公共基金支應。",
        "甲方未依約付款，乙方得暫停後續工程。",
        "上述事實有照片、收據及往來信件可以證明。",
    ),
    "ja": (
        "双方は書面により合意し、口頭の約束は効力を持たない。",
        "借主は期間満了の三か月前までに更新の有無を通知する。",
        "会議は委員長が招集し、担当者が議事録を作成する。",
        "引き渡しの後に生じた損害は買主が負担するものとする。",
        "異議のある者は通知を受けた日から意見を述べることができる。",
        "倉庫の鍵は管理人が預かり、借りるときは名前を書く。",
        "書類に不足があるときは、期限を定めて補正を求める。",
        "荷物は輸送中に濡れ、箱の角がはっきりと壊れていた。",
        "証人は夕方に路地の入口でそのトラックを見たと述べた。",
        "住民総会は昇降機の交換を決め、費用は積立金から出す。",
        "支払いが遅れたときは、次の工事を止めることができる。",
        "この事実は写真と領収書と手紙によって確かめられる。",
    ),
    "en": (
        "The parties agree in writing, and an oral promise has no effect. ",
        "The tenant shall give notice three months before the term ends. ",
        "The chair calls the meeting and names a person to keep the minutes. ",
        "After delivery the buyer bears the risk of loss or damage. ",
        "Any objection must be filed after the notice has been received. ",
        "The caretaker keeps the warehouse key and records each borrower. ",
        "Where a document is missing, the applicant may be asked to supply it. ",
        "The goods became wet in transit and the outer box was broken. ",
        "The witness saw the truck at the corner of the lane that evening. ",
        "The residents voted to replace the lift from the common fund. ",
        "If payment is late, the contractor may suspend further work. ",
        "These facts are shown by photographs, receipts and letters. ",
    ),
}
# Reference number, date and amount on a line of their own, so that a turned page
# which loses its numbers shows it.
NUMBERS = {
    "zh-Hant": "發文字號：北管字第 {a} 號　日期：{y} 年 {m} 月 {d} 日　金額：{n:,} 元",
    "ja": "文書番号：北管第 {a} 号　日付：{y} 年 {m} 月 {d} 日　金額：{n:,} 円",
    "en": "Reference: NP-{a}   Date: {y}-{m:02}-{d:02}   Amount: {n:,}",
}
TITLES = {
    "zh-Hant": ("會議紀錄", "租賃契約書", "點交確認書"),
    "ja": ("議事録", "賃貸借契約書", "引渡確認書"),
    "en": ("Minutes of the Meeting", "Lease Agreement", "Handover Record"),
}
SPARSE = {
    "zh-Hant": (("附件一",), ("本頁以下空白",), ("第 7 頁",), ("證物三", "現場照片"), ("簽名：",)),
    "ja": (("別紙一",), ("以下余白",), ("7 ページ",), ("証拠三", "現場の写真"), ("署名：",)),
    "en": (("Annex A",), ("Blank below",), ("Page 7",), ("Exhibit C", "Photos"), ("Signed:",)),
}
STAMPS = ("北埠行管理處", "校對章", "受付済", "RECEIVED", "驗訖", "承認")
