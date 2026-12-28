"""Fictional text for the document pages: rare characters and tables.

A rare character is one outside the first level of its national standard: Big5
level 1 (5,401 characters, which contain the 4,808 of the Taiwanese common
list) and JIS X 0208 level 1. The written lines use such characters where they
really occur. The sampled lines put a seeded choice from a whole range into
invented names, so that the choice of examples does not decide the result.
"""

import random

# Each group is one page. Names, addresses and cases are invented.
WRITTEN = {
    ("zh-Hant", "persons"): (
        "原告王堃喆、被告林彣珺，於本件均到庭陳述。",
        "證人仉甡、仝瑀宬、邸奭之證詞互核相符。",
        "亓犇與逄淼焱於民國一百十二年簽立和解書。",
        "鄺燊、酆珮瓈、綦龘三人共有系爭土地。",
        "凃玹叡將印章交付其妹凃媗妘保管。",
        "訴訟代理人為黃翃晞律師及郤瓅律師。",
        "被繼承人游阿媃之子為游鋐鎰、游鋆鈐。",
        "告訴人陳芃蓁、陳羿綺、陳旂昀均未到場。",
        "選任辯護人為卓頊暐律師、褚濬龢律師。",
        "債務人闕珵驊應給付債權人厲瑨勛。",
        "鄭暘峯、鄭煊、鄭喆熺為兄弟。",
        "監護人麴灝玥聲請變更住所。",
        "受任人佘翀翯、禤翎到場簽名。",
        "見證人蒯旻翾、粘琹各執一份。",
    ),
    ("zh-Hant", "places"): (
        "門牌為臺北市萬華區艋舺大道一段。",
        "臺南市北門區鯤鯓、茄萣與汫水港一帶。",
        "嘉義縣東石鄉鮕鮘潭段十二地號。",
        "雲林縣崙背鄉坔頭港之養殖漁塭。",
        "桃園市八德區瓦磘里、崁仔腳與墘尾。",
        "新北市坪林區鰎魚堀溪旁之茶園。",
        "花蓮縣壽豐鄉荖溪與鯉魚潭交會處。",
        "金門縣金湖鎮峯上、溪邊與夏興。",
        "香港深水埗、鰂魚涌、大埔滘及赤鱲角。",
        "香港葵涌、石硤尾、西貢蠔涌之貨倉。",
        "福建晉江深滬、廈門滸井與鷺江道。",
        "浙江鄞州、衢州、嵊泗與椒江碼頭。",
        "江蘇盱眙、睢寧、邳州，陝西盩厔、鄠縣。",
        "山東鄆城、郯城、莒縣，江西婺源、鄱陽。",
    ),
    ("zh-Hant", "official"): (
        "被告褫奪公權二年，並追徵犯罪所得。",
        "聲請人瘖啞，由通譯到庭翻譯。",
        "本件孳息自起訴狀繕本送達翌日起算。",
        "契據鈐印模糊，應再覈實原本。",
        "系爭房屋賸餘價金，應賡續提存。",
        "樓板龜裂、門扇窳陋，承租人囤積穀物。",
        "遺產清冊臚列田地、廬舍、耒耜與蓑笠。",
        "齎送公文逾期，主管機關予以申誡、譴責。",
        "抗告意旨牴觸前案判決，應予駁回。",
        "道路隄防、溝洫、涵洞均由鄉公所修葺。",
        "被告搆詞誣陷，並恫嚇、毆擊告訴人。",
        "土地之畸零部分，得合併鬻售。",
        "病歷載有顴骨骨折、眼瞼瘀腫、鼻衄、齲齒。",
        "藥品含蒟蒻、枸櫞酸，並檢出鎘、鉈、鑭。",
    ),
    ("zh-Hant", "variants"): (
        "羣峯相連，鷄犬相聞，牀前掛綫香。",
        "本店搬遷，徧告各界，敬請衆人卽時辦理。",
        "旣有之裏屋，以靑磚、淸水砌成。",
        "眞跡經鑒定，愼重保存於鎭公所。",
        "户口名簿之舊字有吴、温、黄、顔、産。",
        "强弱之强，説明之説，爲何之爲。",
        "礮臺、銹釘、寳物、缽盂、酒盃、麪粉。",
        "恒心與恒產，邨落與烟火，衞生所。",
        "勲章、勳章與勛章，敍述與敘述。",
        "栅門、栢樹、粧奩、綉花、脚踏車。",
        "却步、厠所、厨房、凉亭、决定、减少。",
        "鈎子、鋭利、脱離、悦耳、閲讀、税捐。",
    ),
    ("zh-Hant", "local-languages"): (
        "𪜶兜蹛佇海口，暗時攏𨑨迌到半暝。",
        "伊真𠢕煮食，鼎內的𩵚仔魚芳甲。",
        "𠊎係客家人，𠊎戴在竹東，𠊎兜開店。",
        "𤆬囡仔去看醫生，毋通𢲸伊的手。",
        "阿公𥍉目講古，查某𡢃仔捧茶出來。",
        "巷口的𥴊仔店賣醬油佮豆豉。",
        "過年㓾雞㓾鴨，大家𢯭手煮飯。",
        "我哋搭𨋢上樓，攞啲嘢食，瞓咗未㗎。",
        "佢𠝹開個箱，嗰度冇嘢，咁就返嚟喇。",
    ),
    ("ja", "names-and-places"): (
        "髙橋、𠮷田、濵﨑、栁沢、廣瀨の各氏が出席した。",
        "纐纈弘と彅野誠は、桝形町に住む。",
        "麹町の齋藤、渡邊、渡邉、澤邊の表札。",
        "葛飾の𣘺本と㟢山は従兄弟である。",
        "躑躅ヶ崎、祇園、鰺ヶ沢、鵜沼を巡る。",
        "茨城県の圷、埼玉県の垳、青森県の埖渡。",
        "京都の椥辻、名古屋の杁中、大阪の鴫野。",
        "辻堂、塙町、椚田、枌所、栂池、樗谷。",
        "蛯名、蓜島、葭原、薗田、蘓原、莵道。",
        "鑓水、鍜冶町、鈩町、錺屋町、釛山。",
    ),
    ("ja", "terms"): (
        "証人は齟齬のある供述を繰り返した。",
        "贔屓の店で蕎麦と鱧と鰆を注文した。",
        "顰蹙を買う発言は、邂逅の場にふさわしくない。",
        "魑魅魍魎が跋扈し、霹靂が轟く。",
        "憂鬱な朝、欅の並木で鶺鴒を見た。",
        "贖罪と瑕疵、誣告と賄賂を論ずる。",
        "朧月夜、蟋蟀の声、蜩と鈴虫。",
        "絨毯、屏風、行灯、簞笥、碾臼。",
        "胡坐、跪坐、欠伸、嚔、皸の手当て。",
        "俤、凩、凪、颪、鱚、鯱、鰰、鱩。",
    ),
}
# Sampled ranges and their number of pages, SAMPLED_ROWS rows of three names each.
SAMPLED = (
    ("zh-Hant", "big5-level-2", 3),
    ("zh-Hant", "extension-a", 2),
    ("zh-Hant", "extension-b", 2),
    ("ja", "jis-level-2", 2),
    ("ja", "jis-level-3-4", 1),
)
SAMPLED_ROWS = 14
_SURNAMES = {"zh-Hant": "王李陳林張吳周何江高", "ja": "山川森林石田原村中西"}
_ENDINGS = {"zh-Hant": "明華英文安生平成美玉", "ja": "一二三子太夫人男女美"}


def ideograph(char):
    code = ord(char)
    return 0x3400 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF or 0x20000 <= code <= 0x3FFFF


def _decoded(codec, rows, columns, prefix=b""):
    """The ideographs a double-byte range encodes, in code order."""
    for row in rows:
        for column in columns:
            try:
                text = (prefix + bytes((row, column))).decode(codec)
            except UnicodeDecodeError:
                continue
            if len(text) == 1 and ideograph(text):
                yield text


_BIG5_COLUMNS = (*range(0x40, 0x7F), *range(0xA1, 0xFF))
_JIS_COLUMNS = range(0xA1, 0xFF)
FIRST_LEVEL = {
    "zh-Hant": frozenset(_decoded("big5", range(0xA4, 0xC7), _BIG5_COLUMNS)),
    "ja": frozenset(_decoded("euc_jp", range(0xB0, 0xD0), _JIS_COLUMNS)),
}
_JIS_2 = tuple(_decoded("euc_jp", range(0xD0, 0xF5), _JIS_COLUMNS))
_JIS_2004 = (
    *_decoded("euc_jis_2004", range(0xA1, 0xFF), _JIS_COLUMNS),
    *_decoded("euc_jis_2004", range(0xA1, 0xFF), _JIS_COLUMNS, b"\x8f"),
)
RANGES = {
    "big5-level-2": tuple(_decoded("big5", range(0xC9, 0xFA), _BIG5_COLUMNS)),
    "extension-a": tuple(map(chr, range(0x3400, 0x4DC0))),
    "extension-b": tuple(map(chr, range(0x20000, 0x2A6E0))),
    "jis-level-2": _JIS_2,
    "jis-level-3-4": tuple(sorted(set(_JIS_2004) - set(_JIS_2) - FIRST_LEVEL["ja"])),
}


def rare(text, language):
    return [c for c in text if ideograph(c) and c not in FIRST_LEVEL[language]]


def sampled_pages(language, name, seed, drawable):
    """Rows of three invented names, each with one character of the range.

    ``drawable`` holds one check per page: whether that page's fonts have the character.
    """
    rng = random.Random(f"{seed}-{name}")
    pages, per_page = len(drawable), SAMPLED_ROWS * 3
    need = pages * per_page
    chosen = []
    for char in rng.sample(RANGES[name], len(RANGES[name])):
        if len(chosen) == need:
            break
        if drawable[len(chosen) // per_page](char):
            chosen.append(char)
    if len(chosen) < need:
        raise ValueError(f"The fonts draw too few characters of {name}")
    names = [rng.choice(_SURNAMES[language]) + c + rng.choice(_ENDINGS[language]) for c in chosen]
    rows = ["、".join(names[i : i + 3]) for i in range(0, need, 3)]
    for page in range(pages):
        part = rows[page * SAMPLED_ROWS : (page + 1) * SAMPLED_ROWS]
        yield [f"{number:02}　{row}" for number, row in enumerate(part, 1)]


# Text around the tables, and the words the cells are drawn from.
TABLE_WORDS = {
    "zh-Hant": dict(
        titles=("工程估價單", "修繕費用明細", "設備點交清冊"),
        before="本件工程經雙方會勘後，約定由承攬人依下表所列項目施作，"
        "數量以現場實作為準，單價不含營業稅。",
        after="上列金額經雙方核對無誤，付款期限為驗收合格後三十日內，"
        "逾期按年息百分之五計算遲延利息。",
        side="承攬人應於開工前提出施工計畫書，並投保營造綜合保險。"
        "工作有瑕疵者，定作人得定相當期限請求修補；逾期不修補時，"
        "得自行修補並請求償還必要費用。雙方因本契約涉訟，"
        "合意以契約履行地之法院為第一審管轄法院。",
        beside=(
            "工地應設置圍籬與警告標示，並指派專人維持整潔。"
            "材料進場前，須先送樣品及檢驗報告，經監造單位核可後始得使用。",
            "因天災或不可歸責於雙方之事由致工作停頓時，"
            "得按實際影響天數展延工期，但應於事由發生後七日內以書面通知。",
        ),
        head=("項次", "品名", "規格", "數量", "單位", "單價", "金額"),
        items=(
            ("水泥砂漿粉刷", "厚 15 mm", "坪"),
            ("鋼筋加工組立", "SD420", "公斤"),
            ("防水膠膜", "3.0 mm", "捲"),
            ("鋁門窗", "120×150 cm", "樘"),
            ("電線導管", "PVC 25 mm", "公尺"),
            ("配電箱", "220 V, 60 A", "組"),
            ("拋光石英磚", "60×60 cm", "片"),
            ("給水銅管", "1/2 英寸", "公尺"),
            ("廢棄物清運", "10.5 噸", "車次"),
            ("臨時圍籬", "高 2.4 m", "公尺"),
        ),
        groups=("主體工程", "裝修工程", "水電工程"),
        spans=("分類", "項目", "第一期", "第二期", "合計", "數量", "金額"),
        form=(
            ("姓名", "周明遠", "出生日期", "民國 68 年 3 月 14 日"),
            ("住址", "新竹市東區光明街 12 巷 7 號 5 樓之 1"),
            ("電話", "03-555-0142", "職業", "機械技師"),
            (
                "事由",
                "於 112 年 9 月 8 日 14 時 30 分在工地跌落，左手橈骨骨折，"
                "自付醫療費用 18,460 元，並有三週無法工作。",
            ),
            ("證物", "診斷證明書 1 份、收據 6 張", "備註", "正本另送"),
            ("申請金額", "NT$ 246,300", "核定金額", "NT$ 198,750"),
        ),
    ),
    "ja": dict(
        titles=("工事見積書", "修繕費用明細", "備品引渡一覧"),
        before="本工事は双方の現地確認のうえ、下表の項目について施工する。"
        "数量は実測により、単価に消費税は含まない。",
        after="上記の金額は双方が確認した。支払期限は検査合格の日から"
        "三十日以内とし、遅延損害金は年五分とする。",
        side="受注者は着工前に施工計画書を提出し、工事保険に加入する。"
        "工事に不具合があるときは、発注者は期間を定めて修補を求める"
        "ことができる。期間内に修補しないときは、自ら修補し、"
        "その費用を請求できる。",
        beside=(
            "現場には囲いと警告表示を設け、担当者を置いて清掃を行う。"
            "資材は搬入前に見本と検査報告書を提出し、承認を得て使用する。",
            "天災など双方の責めによらない理由で作業が止まったときは、"
            "影響した日数だけ工期を延長する。通知は七日以内に書面で行う。",
        ),
        head=("番号", "品名", "規格", "数量", "単位", "単価", "金額"),
        items=(
            ("モルタル塗り", "厚 15 mm", "坪"),
            ("鉄筋加工組立", "SD345", "kg"),
            ("防水シート", "3.0 mm", "巻"),
            ("アルミサッシ", "120×150 cm", "組"),
            ("電線管", "PVC 25 mm", "m"),
            ("分電盤", "200 V, 60 A", "面"),
            ("磁器質タイル", "60×60 cm", "枚"),
            ("給水銅管", "1/2 インチ", "m"),
            ("廃材運搬", "10.5 t", "台"),
            ("仮囲い", "高さ 2.4 m", "m"),
        ),
        groups=("躯体工事", "内装工事", "設備工事"),
        spans=("分類", "項目", "第一期", "第二期", "合計", "数量", "金額"),
        form=(
            ("氏名", "森田健一", "生年月日", "昭和 54 年 3 月 14 日"),
            ("住所", "長野県松本市中央 2 丁目 12 番 7 号 501 室"),
            ("電話", "0263-55-0142", "職業", "機械技師"),
            (
                "事由",
                "令和 5 年 9 月 8 日 14 時 30 分、現場で転落し左手首を骨折。"
                "治療費 18,460 円を自費で支払い、三週間休業した。",
            ),
            ("証拠", "診断書 1 通、領収書 6 枚", "備考", "原本は別送"),
            ("申請額", "246,300 円", "決定額", "198,750 円"),
        ),
    ),
    "en": dict(
        titles=("Work Estimate", "Repair Cost Statement", "Equipment Handover List"),
        before="After a joint site visit the contractor carries out the items in the table "
        "below. Quantities follow the measured work, and unit prices exclude tax.",
        after="Both parties have checked the amounts above. Payment is due within thirty "
        "days of acceptance, and late payment bears interest at five percent a year.",
        side="The contractor submits a work plan before starting and insures the works. "
        "Where the work is defective, the client may set a period for repair. After that "
        "period the client may repair it and claim the necessary cost.",
        beside=(
            "The site is fenced and marked with warning signs, and one person keeps it clean. "
            "Samples and test reports are approved before any material is used.",
            "If work stops for a cause that neither party controls, the period is extended by "
            "the days lost. Notice is given in writing within seven days.",
        ),
        head=("No.", "Item", "Type", "Qty", "Unit", "Price", "Amount"),
        items=(
            ("Cement plaster", "15 mm", "bag"),
            ("Steel bars", "SD420", "kg"),
            ("Waterproof film", "3.0 mm", "roll"),
            ("Window frame", "120×150 cm", "set"),
            ("Cable conduit", "PVC 25 mm", "m"),
            ("Switch board", "220 V, 60 A", "set"),
            ("Floor tile", "60×60 cm", "pc"),
            ("Copper pipe", "1/2 inch", "m"),
            ("Waste removal", "10.5 t", "trip"),
            ("Site fence", "2.4 m high", "m"),
        ),
        groups=("Structure", "Interior", "Services"),
        spans=("Group", "Item", "Phase one", "Phase two", "Total", "Qty", "Amount"),
        form=(
            ("Name", "Morgan Hale", "Born", "14 March 1979"),
            ("Address", "Flat 5, 7 Harbour Lane, Northpier"),
            ("Phone", "555-0142", "Job", "Technician"),
            (
                "Event",
                "On 8 September at 14:30 fell at the site and broke the left wrist, paid "
                "18,460 for treatment and could not work for three weeks.",
            ),
            ("Proof", "1 certificate, 6 receipts", "Note", "Originals sent"),
            ("Claimed", "246,300", "Allowed", "198,750"),
        ),
    ),
}
