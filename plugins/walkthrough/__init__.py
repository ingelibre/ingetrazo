# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Walkthrough — walk through the open model with our engineer, in third person.

Press Play (in the Walkthrough toolbar, beside Walk and First Person, and
in the Camera menu): the 2D engineer of the model becomes the 3D one where
he stands — or he appears on the floor in the middle of the view when the
model has none — and the camera stands behind him. W A S D walk, Shift runs, dragging the mouse turns the camera
round him, the wheel brings the camera nearer or further, Space jumps, C
sits on the bench he looks at (or where he stands) and gets up, holding E
goes through walls and doors, F opens the door in front of him when it has
a hinge, Esc leaves. He climbs stairs and ramps and cat
ladders and poles, stops at walls and
falls off edges; a little plan in the corner shows where he is. The model is only looked at: no undo
step, nothing saved, and the camera goes back where it was.
"""
from __future__ import annotations

import logging

log = logging.getLogger("ingetrazo.plugins")

__version__ = "1.0"

KEY = "walkthrough"
TOOLBAR = "walkthrough_toolbar"

TEXTS = {
    "es": {
        "name": "Recorrido",
        "play": "Recorrer el modelo",
        "play_tip": "Recorre el modelo con el ingeniero, en tercera persona",
        "exit": "Salir del recorrido",
        "sit": "Sentarse / levantarse",
        "help": [("W A S D", "caminar"), ("Mayús", "correr"),
                 ("Arrastrar", "girar la cámara"),
                 ("Rueda", "acercar / alejar la cámara"),
                 ("Espacio", "saltar"),
                 ("C", "sentarse en lo que mira / levantarse"),
                 ("E (mantener)", "atravesar paredes y puertas"),
                 ("F", "abrir o accionar lo que tiene delante"),
                 ("W / S", "subir / bajar una escalera o un poste"),
                 ("G / P", "saludar / mirar el plano y señalar"),
                 ("H", "ocultar / mostrar esta ayuda"),
                 ("Esc", "salir"),
                 ("Mando", "sticks: caminar y cámara"),
                 ("", "A saltar · B sentarse · X atravesar"),
                 ("", "Y puertas · L3 correr · Back ayuda")],
        "help_hint": ("H", "atajos"),
    },
    "en": {
        "name": "Walkthrough",
        "play": "Walk through the model",
        "play_tip": "Walk through the model with the engineer, in third "
                    "person",
        "exit": "Leave the walkthrough",
        "sit": "Sit down / stand up",
        "help": [("W A S D", "walk"), ("Shift", "run"),
                 ("Drag", "turn the camera"),
                 ("Wheel", "camera nearer / further"),
                 ("Space", "jump"),
                 ("C", "sit on what he looks at / stand up"),
                 ("E (hold)", "go through walls and doors"),
                 ("F", "open, close or work what is in front"),
                 ("W / S", "up / down a ladder or a pole"),
                 ("G / P", "greet / look at the plan and point"),
                 ("H", "hide / show these keys"),
                 ("Esc", "leave"),
                 ("Gamepad", "sticks: walk and camera"),
                 ("", "A jump · B sit · X go through"),
                 ("", "Y doors · L3 run · Back keys")],
        "help_hint": ("H", "keys"),
    },
    "ar": {
        "name": "تجول",
        "play": "تجوّل في النموذج",
        "play_tip": "تجوّل في النموذج مع المهندس، بمنظور الشخص الثالث",
        "exit": "الخروج من التجول",
        "sit": "اجلس / قف",
        "help": [
            ("W A S D", "المشي"),
            ("Shift", "الركض"),
            ("سحب", "تدوير الكاميرا"),
            ("العجلة", "تقريب / إبعاد الكاميرا"),
            ("Space", "القفز"),
            ("C", "الجلوس على ما ينظر إليه / الوقوف"),
            ("E (مطوّلاً)", "عبور الجدران والأبواب"),
            ("F", "فتح أو تشغيل ما أمامه"),
            ("W / S", "صعود / نزول سلّم أو عمود"),
            ("G / P", "التحية / النظر إلى المخطط والإشارة"),
            ("H", "إخفاء / إظهار هذه المفاتيح"),
            ("Esc", "خروج"),
            ("ذراع التحكم", "العصوان: المشي والكاميرا"),
            ("", "A قفز · B جلوس · X عبور"),
            ("", "Y أبواب · L3 ركض · Back مفاتيح"),
        ],
        "help_hint": ("H", "المفاتيح"),
    },
    "bg": {
        "name": "Обхождане на модела",
        "play": "Обходи модела",
        "play_tip": "Обходи модела с инженера, от трето лице",
        "exit": "Изход от обхождането",
        "sit": "Сядане / ставане",
        "help": [
            ("W A S D", "ходене"),
            ("Shift", "бягане"),
            ("Плъзгане", "завъртане на камерата"),
            ("Колелце", "камера по-близо / по-далеч"),
            ("Интервал", "скок"),
            ("C", "сядане върху гледаното / ставане"),
            ("E (задръж)", "през стени и врати"),
            ("F", "отваряне или задействане отпред"),
            ("W / S", "нагоре / надолу по стълба или стълб"),
            ("G / P", "поздрав / поглед в плана и посочване"),
            ("H", "скриване / показване на клавишите"),
            ("Esc", "изход"),
            ("Геймпад", "стикове: ходене и камера"),
            ("", "A скок · B сядане · X преминаване"),
            ("", "Y врати · L3 бягане · Back клавиши"),
        ],
        "help_hint": ("H", "клавиши"),
    },
    "ca": {
        "name": "Passeig",
        "play": "Recórrer el model",
        "play_tip": "Recorre el model amb l'enginyer, en tercera persona",
        "exit": "Surt del passeig",
        "sit": "Seure / aixecar-se",
        "help": [
            ("W A S D", "caminar"),
            ("Maj", "córrer"),
            ("Arrossegar", "girar la càmera"),
            ("Roda", "apropar / allunyar la càmera"),
            ("Espai", "saltar"),
            ("C", "seure on mira / aixecar-se"),
            ("E (mantenir)", "travessar parets i portes"),
            ("F", "obrir o accionar el que té davant"),
            ("W / S", "pujar / baixar una escala o un pal"),
            ("G / P", "saludar / mirar el plànol i assenyalar"),
            ("H", "amagar / mostrar aquesta ajuda"),
            ("Esc", "sortir"),
            ("Comandament", "palanques: caminar i càmera"),
            ("", "A saltar · B seure · X travessar"),
            ("", "Y portes · L3 córrer · Back ajuda"),
        ],
        "help_hint": ("H", "dreceres"),
    },
    "de": {
        "name": "Begehung",
        "play": "Modell begehen",
        "play_tip": "Das Modell mit dem Ingenieur begehen, in der dritten Person",
        "exit": "Begehung beenden",
        "sit": "Hinsetzen / aufstehen",
        "help": [
            ("W A S D", "gehen"),
            ("Umschalt", "rennen"),
            ("Ziehen", "Kamera drehen"),
            ("Mausrad", "Kamera näher / weiter"),
            ("Leertaste", "springen"),
            ("C", "auf das Angeschaute setzen / aufstehen"),
            ("E (halten)", "durch Wände und Türen"),
            ("F", "Davorliegendes öffnen oder bedienen"),
            ("W / S", "Leiter oder Stange hoch / runter"),
            ("G / P", "grüßen / in den Plan schauen und zeigen"),
            ("H", "Tastenhilfe aus- / einblenden"),
            ("Esc", "beenden"),
            ("Gamepad", "Sticks: gehen und Kamera"),
            ("", "A springen · B sitzen · X durchgehen"),
            ("", "Y Türen · L3 rennen · Back Hilfe"),
        ],
        "help_hint": ("H", "Tasten"),
    },
    "el": {
        "name": "Περιήγηση πεζή",
        "play": "Περιήγηση στο μοντέλο",
        "play_tip": "Περιηγηθείτε στο μοντέλο με τον μηχανικό, σε τρίτο πρόσωπο",
        "exit": "Έξοδος από την περιήγηση",
        "sit": "Κάθισμα / σήκωμα",
        "help": [
            ("W A S D", "περπάτημα"),
            ("Shift", "τρέξιμο"),
            ("Σύρσιμο", "περιστροφή κάμερας"),
            ("Ροδέλα", "κάμερα πιο κοντά / μακριά"),
            ("Διάστημα", "άλμα"),
            ("C", "κάθισμα σε ό,τι κοιτά / σήκωμα"),
            ("E (κράτημα)", "πέρασμα από τοίχους και πόρτες"),
            ("F", "άνοιγμα ή χειρισμός μπροστά του"),
            ("W / S", "ανέβασμα / κατέβασμα σκάλας ή στύλου"),
            ("G / P", "χαιρετισμός / ματιά στο σχέδιο και δείξιμο"),
            ("H", "απόκρυψη / εμφάνιση πλήκτρων"),
            ("Esc", "έξοδος"),
            ("Χειριστήριο", "μοχλοί: περπάτημα και κάμερα"),
            ("", "A άλμα · B κάθισμα · X πέρασμα"),
            ("", "Y πόρτες · L3 τρέξιμο · Back πλήκτρα"),
        ],
        "help_hint": ("H", "πλήκτρα"),
    },
    "eu": {
        "name": "Ibilaldia",
        "play": "Ibili modeloan zehar",
        "play_tip": "Ibili modeloan zehar ingeniariarekin, hirugarren pertsonan",
        "exit": "Irten ibilalditik",
        "sit": "Eseri / altxatu",
        "help": [
            ("W A S D", "ibili"),
            ("Shift", "korrika"),
            ("Arrastatu", "kamera biratu"),
            ("Gurpila", "kamera hurbildu / urrundu"),
            ("Zuriunea", "jauzi"),
            ("C", "begiratzen duenean eseri / altxatu"),
            ("E (eutsi)", "hormak eta ateak zeharkatu"),
            ("F", "aurrean duena ireki edo eragin"),
            ("W / S", "eskaileran edo zutoinean gora / behera"),
            ("G / P", "agurtu / planoari begiratu eta seinalatu"),
            ("H", "laguntza hau ezkutatu / erakutsi"),
            ("Esc", "irten"),
            ("Kontrolagailua", "makilak: ibili eta kamera"),
            ("", "A jauzi · B eseri · X zeharkatu"),
            ("", "Y ateak · L3 korrika · Back laguntza"),
        ],
        "help_hint": ("H", "lasterbideak"),
    },
    "fr": {
        "name": "Visite virtuelle",
        "play": "Parcourir le modèle",
        "play_tip": "Parcourez le modèle avec l'ingénieur, à la troisième personne",
        "exit": "Quitter la visite",
        "sit": "S'asseoir / se lever",
        "help": [
            ("W A S D", "marcher"),
            ("Maj", "courir"),
            ("Glisser", "tourner la caméra"),
            ("Molette", "caméra plus près / plus loin"),
            ("Espace", "sauter"),
            ("C", "s'asseoir sur ce qu'il regarde / se lever"),
            ("E (maintenir)", "traverser murs et portes"),
            ("F", "ouvrir ou actionner ce qui est devant"),
            ("W / S", "monter / descendre une échelle ou un poteau"),
            ("G / P", "saluer / regarder le plan et pointer"),
            ("H", "masquer / afficher cette aide"),
            ("Échap", "quitter"),
            ("Manette", "sticks : marcher et caméra"),
            ("", "A sauter · B s'asseoir · X traverser"),
            ("", "Y portes · L3 courir · Back aide"),
        ],
        "help_hint": ("H", "raccourcis"),
    },
    "id": {
        "name": "Jelajah",
        "play": "Jelajahi model",
        "play_tip": "Jelajahi model bersama insinyur, dari sudut orang ketiga",
        "exit": "Keluar dari jelajah",
        "sit": "Duduk / berdiri",
        "help": [
            ("W A S D", "berjalan"),
            ("Shift", "berlari"),
            ("Seret", "putar kamera"),
            ("Roda", "kamera dekat / jauh"),
            ("Spasi", "melompat"),
            ("C", "duduk di yang dilihat / berdiri"),
            ("E (tahan)", "menembus dinding dan pintu"),
            ("F", "buka atau operasikan yang di depan"),
            ("W / S", "naik / turun tangga atau tiang"),
            ("G / P", "menyapa / lihat denah dan menunjuk"),
            ("H", "sembunyikan / tampilkan bantuan"),
            ("Esc", "keluar"),
            ("Gamepad", "stik: berjalan dan kamera"),
            ("", "A lompat · B duduk · X tembus"),
            ("", "Y pintu · L3 lari · Back bantuan"),
        ],
        "help_hint": ("H", "pintasan"),
    },
    "it": {
        "name": "Percorso virtuale",
        "play": "Percorri il modello",
        "play_tip": "Percorri il modello con l'ingegnere, in terza persona",
        "exit": "Esci dal percorso",
        "sit": "Siediti / alzati",
        "help": [
            ("W A S D", "camminare"),
            ("Maiusc", "correre"),
            ("Trascina", "ruota la camera"),
            ("Rotella", "camera più vicina / lontana"),
            ("Spazio", "saltare"),
            ("C", "sedersi su ciò che guarda / alzarsi"),
            ("E (tieni premuto)", "attraversa muri e porte"),
            ("F", "apri o aziona ciò che ha davanti"),
            ("W / S", "sali / scendi una scala o un palo"),
            ("G / P", "saluta / guarda la pianta e indica"),
            ("H", "nascondi / mostra questo aiuto"),
            ("Esc", "esci"),
            ("Gamepad", "stick: cammina e camera"),
            ("", "A salta · B siediti · X attraversa"),
            ("", "Y porte · L3 corri · Back aiuto"),
        ],
        "help_hint": ("H", "scorciatoie"),
    },
    "ja": {
        "name": "ウォークスルー",
        "play": "モデルを歩く",
        "play_tip": "技術者と一緒に三人称視点でモデル内を歩きます",
        "exit": "ウォークスルーを終了",
        "sit": "座る / 立つ",
        "help": [
            ("W A S D", "歩く"),
            ("Shift", "走る"),
            ("ドラッグ", "カメラを回す"),
            ("ホイール", "カメラを近づける / 離す"),
            ("Space", "ジャンプ"),
            ("C", "見ている物に座る / 立つ"),
            ("E (長押し)", "壁やドアを通り抜ける"),
            ("F", "目の前の物を開ける・操作する"),
            ("W / S", "はしごや柱を上る / 下りる"),
            ("G / P", "挨拶 / 図面を見て指さす"),
            ("H", "このヘルプを隠す / 表示"),
            ("Esc", "終了"),
            ("ゲームパッド", "スティック: 歩行とカメラ"),
            ("", "A ジャンプ · B 座る · X 通り抜け"),
            ("", "Y ドア · L3 走る · Back ヘルプ"),
        ],
        "help_hint": ("H", "ショートカット"),
    },
    "ko": {
        "name": "워크스루",
        "play": "모델 둘러보기",
        "play_tip": "엔지니어와 함께 3인칭으로 모델을 둘러봅니다",
        "exit": "워크스루 종료",
        "sit": "앉기 / 일어서기",
        "help": [
            ("W A S D", "걷기"),
            ("Shift", "달리기"),
            ("드래그", "카메라 회전"),
            ("휠", "카메라 가까이 / 멀리"),
            ("Space", "점프"),
            ("C", "바라보는 곳에 앉기 / 일어서기"),
            ("E (누르고 있기)", "벽과 문 통과"),
            ("F", "앞에 있는 것 열기·작동"),
            ("W / S", "사다리나 기둥 오르기 / 내리기"),
            ("G / P", "인사 / 도면 보며 가리키기"),
            ("H", "이 도움말 숨기기 / 표시"),
            ("Esc", "나가기"),
            ("게임패드", "스틱: 걷기와 카메라"),
            ("", "A 점프 · B 앉기 · X 통과"),
            ("", "Y 문 · L3 달리기 · Back 도움말"),
        ],
        "help_hint": ("H", "단축키"),
    },
    "lo": {
        "name": "ການຍ່າງສຳຫຼວດ",
        "play": "ຍ່າງສຳຫຼວດແບບຈຳລອງ",
        "play_tip": "ຍ່າງສຳຫຼວດແບບຈຳລອງກັບວິສະວະກອນ, ມຸມມອງບຸກຄົນທີສາມ",
        "exit": "ອອກຈາກການຍ່າງສຳຫຼວດ",
        "sit": "ນັ່ງ / ລຸກຂຶ້ນ",
        "help": [
            ("W A S D", "ຍ່າງ"),
            ("Shift", "ແລ່ນ"),
            ("ລາກ", "ໝຸນກ້ອງ"),
            ("ລໍ້ເມົາສ໌", "ກ້ອງໃກ້ / ໄກ"),
            ("Space", "ກະໂດດ"),
            ("C", "ນັ່ງບ່ອນທີ່ເບິ່ງ / ລຸກຂຶ້ນ"),
            ("E (ກົດຄ້າງ)", "ທະລຸກຳແພງ ແລະ ປະຕູ"),
            ("F", "ເປີດ ຫຼື ໃຊ້ສິ່ງທີ່ຢູ່ທາງໜ້າ"),
            ("W / S", "ຂຶ້ນ / ລົງ ຂັ້ນໄດ ຫຼື ເສົາ"),
            ("G / P", "ທັກທາຍ / ເບິ່ງແຜນ ແລະ ຊີ້"),
            ("H", "ເຊື່ອງ / ສະແດງ ຄຳແນະນຳນີ້"),
            ("Esc", "ອອກ"),
            ("ຈອຍເກມ", "ຄັນບັງຄັບ: ຍ່າງ ແລະ ກ້ອງ"),
            ("", "A ກະໂດດ · B ນັ່ງ · X ທະລຸ"),
            ("", "Y ປະຕູ · L3 ແລ່ນ · Back ຊ່ວຍ"),
        ],
        "help_hint": ("H", "ປຸ່ມລັດ"),
    },
    "mk": {
        "name": "Пешачка обиколка",
        "play": "Прошетај низ моделот",
        "play_tip": "Прошетај низ моделот со инженерот, во трето лице",
        "exit": "Излези од обиколката",
        "sit": "Седни / стани",
        "help": [
            ("W A S D", "одење"),
            ("Shift", "трчање"),
            ("Влечење", "вртење на камерата"),
            ("Тркалце", "камера поблиску / подалеку"),
            ("Празно место", "скок"),
            ("C", "седнување на она што гледа / станување"),
            ("E (држи)", "низ ѕидови и врати"),
            ("F", "отвори или активирај го пред него"),
            ("W / S", "нагоре / надолу по скала или столб"),
            ("G / P", "поздрав / гледа во планот и покажува"),
            ("H", "скриј / прикажи ја помошта"),
            ("Esc", "излез"),
            ("Гејмпад", "стапчиња: одење и камера"),
            ("", "A скок · B седни · X помини"),
            ("", "Y врати · L3 трчај · Back помош"),
        ],
        "help_hint": ("H", "кратенки"),
    },
    "pl": {
        "name": "Spacer po modelu",
        "play": "Przejdź się po modelu",
        "play_tip": "Przejdź się po modelu z inżynierem, w trzeciej osobie",
        "exit": "Zakończ spacer",
        "sit": "Usiądź / wstań",
        "help": [
            ("W A S D", "chodzenie"),
            ("Shift", "bieg"),
            ("Przeciągnij", "obrót kamery"),
            ("Kółko", "kamera bliżej / dalej"),
            ("Spacja", "skok"),
            ("C", "usiądź na tym, na co patrzy / wstań"),
            ("E (przytrzymaj)", "przez ściany i drzwi"),
            ("F", "otwórz lub uruchom to, co z przodu"),
            ("W / S", "w górę / w dół po drabinie lub słupie"),
            ("G / P", "przywitaj / spójrz w plan i wskaż"),
            ("H", "ukryj / pokaż tę pomoc"),
            ("Esc", "wyjście"),
            ("Pad", "gałki: chodzenie i kamera"),
            ("", "A skok · B siad · X przejście"),
            ("", "Y drzwi · L3 bieg · Back pomoc"),
        ],
        "help_hint": ("H", "skróty"),
    },
    "pt-BR": {
        "name": "Passeio",
        "play": "Percorrer o modelo",
        "play_tip": "Percorra o modelo com o engenheiro, em terceira pessoa",
        "exit": "Sair do passeio",
        "sit": "Sentar / levantar",
        "help": [
            ("W A S D", "andar"),
            ("Shift", "correr"),
            ("Arrastar", "girar a câmera"),
            ("Roda", "aproximar / afastar a câmera"),
            ("Espaço", "pular"),
            ("C", "sentar no que olha / levantar"),
            ("E (segurar)", "atravessar paredes e portas"),
            ("F", "abrir ou acionar o que está à frente"),
            ("W / S", "subir / descer escada ou poste"),
            ("G / P", "acenar / olhar a planta e apontar"),
            ("H", "ocultar / mostrar esta ajuda"),
            ("Esc", "sair"),
            ("Controle", "alavancas: andar e câmera"),
            ("", "A pular · B sentar · X atravessar"),
            ("", "Y portas · L3 correr · Back ajuda"),
        ],
        "help_hint": ("H", "atalhos"),
    },
    "ro": {
        "name": "Parcurgere",
        "play": "Parcurge modelul",
        "play_tip": "Parcurge modelul cu inginerul, la persoana a treia",
        "exit": "Ieși din parcurgere",
        "sit": "Așază-te / ridică-te",
        "help": [
            ("W A S D", "mers"),
            ("Shift", "alergare"),
            ("Tragere", "rotire cameră"),
            ("Rotiță", "cameră mai aproape / departe"),
            ("Spațiu", "săritură"),
            ("C", "așezare pe ce privește / ridicare"),
            ("E (ține apăsat)", "prin pereți și uși"),
            ("F", "deschide sau acționează ce e în față"),
            ("W / S", "urcă / coboară o scară sau un stâlp"),
            ("G / P", "salut / privește planul și arată"),
            ("H", "ascunde / arată acest ajutor"),
            ("Esc", "ieșire"),
            ("Gamepad", "stick-uri: mers și cameră"),
            ("", "A săritură · B șezut · X trecere"),
            ("", "Y uși · L3 alergare · Back ajutor"),
        ],
        "help_hint": ("H", "taste"),
    },
    "ru": {
        "name": "Обход",
        "play": "Пройтись по модели",
        "play_tip": "Пройдитесь по модели вместе с инженером, от третьего лица",
        "exit": "Выйти из обхода",
        "sit": "Сесть / встать",
        "help": [
            ("W A S D", "ходьба"),
            ("Shift", "бег"),
            ("Перетаскивание", "поворот камеры"),
            ("Колесо", "камера ближе / дальше"),
            ("Пробел", "прыжок"),
            ("C", "сесть на то, куда смотрит / встать"),
            ("E (удерживать)", "сквозь стены и двери"),
            ("F", "открыть или включить то, что впереди"),
            ("W / S", "вверх / вниз по лестнице или шесту"),
            ("G / P", "приветствие / взгляд в план и жест"),
            ("H", "скрыть / показать подсказку"),
            ("Esc", "выход"),
            ("Геймпад", "стики: ходьба и камера"),
            ("", "A прыжок · B сесть · X сквозь"),
            ("", "Y двери · L3 бег · Back подсказка"),
        ],
        "help_hint": ("H", "клавиши"),
    },
    "sr": {
        "name": "Шетња кроз модел",
        "play": "Прошетај кроз модел",
        "play_tip": "Прошетај кроз модел са инжењером, у трећем лицу",
        "exit": "Изађи из шетње",
        "sit": "Седи / устани",
        "help": [
            ("W A S D", "ходање"),
            ("Shift", "трчање"),
            ("Превлачење", "окретање камере"),
            ("Точкић", "камера ближе / даље"),
            ("Размак", "скок"),
            ("C", "седање на оно што гледа / устајање"),
            ("E (држи)", "кроз зидове и врата"),
            ("F", "отвори или покрени оно испред"),
            ("W / S", "горе / доле уз мердевине или стуб"),
            ("G / P", "поздрав / поглед у план и показивање"),
            ("H", "сакриј / прикажи ову помоћ"),
            ("Esc", "излаз"),
            ("Гејмпед", "палице: ходање и камера"),
            ("", "A скок · B седи · X прођи"),
            ("", "Y врата · L3 трчи · Back помоћ"),
        ],
        "help_hint": ("H", "пречице"),
    },
    "th": {
        "name": "เดินสำรวจ",
        "play": "เดินสำรวจโมเดล",
        "play_tip": "เดินสำรวจโมเดลกับวิศวกรในมุมมองบุคคลที่สาม",
        "exit": "ออกจากการเดินสำรวจ",
        "sit": "นั่ง / ลุกขึ้น",
        "help": [
            ("W A S D", "เดิน"),
            ("Shift", "วิ่ง"),
            ("ลาก", "หมุนกล้อง"),
            ("ล้อเมาส์", "กล้องใกล้ / ไกล"),
            ("Space", "กระโดด"),
            ("C", "นั่งบนสิ่งที่มอง / ลุกขึ้น"),
            ("E (กดค้าง)", "ทะลุกำแพงและประตู"),
            ("F", "เปิดหรือใช้งานสิ่งที่อยู่ข้างหน้า"),
            ("W / S", "ขึ้น / ลง บันไดลิงหรือเสา"),
            ("G / P", "ทักทาย / ดูแปลนแล้วชี้"),
            ("H", "ซ่อน / แสดงคำแนะนำนี้"),
            ("Esc", "ออก"),
            ("จอยเกม", "แท่งควบคุม: เดินและกล้อง"),
            ("", "A กระโดด · B นั่ง · X ทะลุ"),
            ("", "Y ประตู · L3 วิ่ง · Back ช่วยเหลือ"),
        ],
        "help_hint": ("H", "ปุ่มลัด"),
    },
    "tr": {
        "name": "Modelde gezinme",
        "play": "Modelde gezin",
        "play_tip": "Mühendisle birlikte modelde üçüncü şahıs görünümüyle gezinin",
        "exit": "Gezinmeden çık",
        "sit": "Otur / kalk",
        "help": [
            ("W A S D", "yürü"),
            ("Shift", "koş"),
            ("Sürükle", "kamerayı döndür"),
            ("Tekerlek", "kamera yakın / uzak"),
            ("Boşluk", "zıpla"),
            ("C", "baktığı yere otur / kalk"),
            ("E (basılı tut)", "duvar ve kapılardan geç"),
            ("F", "öndekini aç veya çalıştır"),
            ("W / S", "merdiven veya direkte yukarı / aşağı"),
            ("G / P", "selamla / plana bak ve göster"),
            ("H", "bu yardımı gizle / göster"),
            ("Esc", "çık"),
            ("Oyun kumandası", "çubuklar: yürü ve kamera"),
            ("", "A zıpla · B otur · X geç"),
            ("", "Y kapılar · L3 koş · Back yardım"),
        ],
        "help_hint": ("H", "kısayollar"),
    },
    "uk": {
        "name": "Прогулянка",
        "play": "Пройтися моделлю",
        "play_tip": "Пройдіться моделлю разом з інженером, від третьої особи",
        "exit": "Вийти з прогулянки",
        "sit": "Сісти / встати",
        "help": [
            ("W A S D", "ходьба"),
            ("Shift", "біг"),
            ("Перетягування", "поворот камери"),
            ("Коліщатко", "камера ближче / далі"),
            ("Пробіл", "стрибок"),
            ("C", "сісти на те, куди дивиться / встати"),
            ("E (утримувати)", "крізь стіни та двері"),
            ("F", "відчинити чи ввімкнути те, що попереду"),
            ("W / S", "вгору / вниз драбиною чи жердиною"),
            ("G / P", "привітання / погляд у план і жест"),
            ("H", "сховати / показати підказку"),
            ("Esc", "вихід"),
            ("Геймпад", "стіки: ходьба і камера"),
            ("", "A стрибок · B сісти · X крізь"),
            ("", "Y двері · L3 біг · Back підказка"),
        ],
        "help_hint": ("H", "клавіші"),
    },
    "vi": {
        "name": "Tham quan ảo",
        "play": "Tham quan mô hình",
        "play_tip": "Đi tham quan mô hình cùng kỹ sư, ở góc nhìn thứ ba",
        "exit": "Thoát tham quan",
        "sit": "Ngồi / đứng dậy",
        "help": [
            ("W A S D", "đi bộ"),
            ("Shift", "chạy"),
            ("Kéo", "xoay camera"),
            ("Con lăn", "camera gần / xa"),
            ("Space", "nhảy"),
            ("C", "ngồi lên chỗ đang nhìn / đứng dậy"),
            ("E (giữ)", "xuyên tường và cửa"),
            ("F", "mở hoặc vận hành vật phía trước"),
            ("W / S", "lên / xuống thang hoặc cột"),
            ("G / P", "chào / xem bản vẽ và chỉ"),
            ("H", "ẩn / hiện trợ giúp này"),
            ("Esc", "thoát"),
            ("Tay cầm", "cần: đi bộ và camera"),
            ("", "A nhảy · B ngồi · X xuyên"),
            ("", "Y cửa · L3 chạy · Back trợ giúp"),
        ],
        "help_hint": ("H", "phím tắt"),
    },
    "zh-CN": {
        "name": "步行模式",
        "play": "漫游模型",
        "play_tip": "与工程师一起以第三人称漫游模型",
        "exit": "退出步行模式",
        "sit": "坐下 / 站起",
        "help": [
            ("W A S D", "行走"),
            ("Shift", "奔跑"),
            ("拖动", "旋转相机"),
            ("滚轮", "相机拉近 / 拉远"),
            ("空格", "跳跃"),
            ("C", "坐到所看之处 / 站起"),
            ("E (按住)", "穿过墙壁和门"),
            ("F", "打开或操作前方物体"),
            ("W / S", "上 / 下梯子或杆子"),
            ("G / P", "打招呼 / 看图纸并指点"),
            ("H", "隐藏 / 显示此帮助"),
            ("Esc", "退出"),
            ("手柄", "摇杆：行走和相机"),
            ("", "A 跳跃 · B 坐下 · X 穿过"),
            ("", "Y 门 · L3 奔跑 · Back 帮助"),
        ],
        "help_hint": ("H", "快捷键"),
    },
    "zh-TW": {
        "name": "漫遊",
        "play": "漫遊模型",
        "play_tip": "與工程師一起以第三人稱漫遊模型",
        "exit": "離開漫遊",
        "sit": "坐下 / 站起",
        "help": [
            ("W A S D", "行走"),
            ("Shift", "奔跑"),
            ("拖曳", "轉動鏡頭"),
            ("滾輪", "鏡頭拉近 / 拉遠"),
            ("空白鍵", "跳躍"),
            ("C", "坐到所看之處 / 站起"),
            ("E (按住)", "穿過牆壁和門"),
            ("F", "開啟或操作前方物件"),
            ("W / S", "上 / 下梯子或桿子"),
            ("G / P", "打招呼 / 看圖面並指點"),
            ("H", "隱藏 / 顯示此說明"),
            ("Esc", "離開"),
            ("手把", "搖桿：行走與鏡頭"),
            ("", "A 跳躍 · B 坐下 · X 穿過"),
            ("", "Y 門 · L3 奔跑 · Back 說明"),
        ],
        "help_hint": ("H", "快速鍵"),
    },
}


def texts():
    try:
        from core.i18n import current_language
        lang = current_language()
    except Exception:  # noqa: BLE001
        lang = "en"
    base = lang.split("-", 1)[0]
    return TEXTS.get(lang) or TEXTS.get(base) or TEXTS[
        "es" if base == "gl" else "en"]


class Walkthrough:
    """The extension in one window: its walk, menu entry and toolbar."""

    def __init__(self, app) -> None:
        from .minimap import MiniMap
        from .walker import Walk
        self.app = app
        self.t = texts()
        self.minimap = MiniMap(app)
        self.walk = Walk(app, self.t, minimap=self.minimap,
                         on_change=self.refresh)
        self.toolbar = None
        self.actions = {}

    @property
    def playing(self) -> bool:
        return self.walk.playing

    def play(self) -> bool:
        """Start (or start again) the walk from the view as it is now."""
        if self.walk.playing:
            return True
        try:
            return self.walk.start()
        except Exception:  # noqa: BLE001 — a failed start leaves no trace
            log.exception("walkthrough: could not start")
            self.walk.stop()
            return False

    def stop(self) -> None:
        self.walk.stop()

    def toggle_sit(self) -> None:
        if self.walk.playing:
            self.walk.toggle_sit()

    def refresh(self) -> None:
        """The toolbar follows the walk: Exit and Sit only while playing."""
        on = self.walk.playing
        acts = self.actions
        if not acts:
            return
        try:
            acts["play"].setEnabled(not on)
            acts["exit"].setEnabled(on)
            acts["sit"].setEnabled(on)
            acts["sit"].setChecked(on and self.walk.seated)
        except RuntimeError:            # the window is going away
            pass

    def build(self) -> None:
        """Play, Sit and Exit join the Walkthrough tools (Position Camera,
        Walk, Look Around, First Person): in their toolbar and under them in
        the Camera menu. A window without that toolbar (an older IngeTrazo
        running this as a user extension) gets a menu entry and a toolbar
        of its own instead."""
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QToolBar
        t, app = self.t, self.app
        window = getattr(app, "window", None)
        paseo = (getattr(window, "toolbars", None) or {}).get("walkthrough")
        if window is None or not hasattr(window, "addToolBar"):
            app.add_menu_action(t["play"], self.play, tip=t["play_tip"])
            return
        try:
            from views.icons import tool_icon
        except ImportError:  # pragma: no cover — outside the app
            def tool_icon(_key):
                from PySide6.QtGui import QIcon
                return QIcon()
        if paseo is None:
            app.add_menu_action(t["play"], self.play, tip=t["play_tip"])
            bar = QToolBar(t["name"], window)
            bar.setObjectName(TOOLBAR)
        else:
            bar = paseo
            bar.addSeparator()
        menu = self._camera_menu(window) if paseo is not None else None
        if menu is not None:
            menu.addSeparator()
        for key, icon, text, fn in (
                ("play", "walkthrough_play", t["play"], self.play),
                ("sit", "walkthrough_sit", t["sit"], self.toggle_sit),
                ("exit", "walkthrough_exit", t["exit"], self.stop)):
            act = QAction(tool_icon(icon), text, window)
            act.setToolTip(text)
            act.setStatusTip(t["play_tip"] if key == "play" else text)
            act.triggered.connect(lambda _c=False, f=fn: f())
            bar.addAction(act)
            if menu is not None:
                menu.addAction(act)
            self.actions[key] = act
        self.actions["sit"].setCheckable(True)
        if paseo is None:
            window.addToolBar(bar)
            restore = getattr(app, "restore_toolbar_layout", None)
            if restore is not None:
                restore()
        self.toolbar = bar
        self.refresh()

    @staticmethod
    def _camera_menu(window):
        """The menu First Person stands in (Camera), or None."""
        act = (getattr(window, "_tool_actions", None) or {}).get("first_person")
        if act is None:
            return None
        from PySide6.QtWidgets import QMenu
        for obj in act.associatedObjects():
            if isinstance(obj, QMenu):
                return obj
        return None


def setup(app) -> None:
    ext = Walkthrough(app)
    ext.build()
    app._walkthrough = ext
