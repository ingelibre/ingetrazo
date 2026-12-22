# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Hinges — doors, lids, drawers and sliding panels that open and close.

Right-click a group or component ▸ Hinge: say what it is (a door with the
hinge on the left or on the right, a lid, a drawer, a sliding panel, or an
axis of your own given with two clicks) and then Open / Close. It opens in
front of you and each time is one undo step; the piece keeps its hinge when
it is moved, copied or saved. «Interact» (Extensions) lets you go round the
model opening things with a click — also pieces inside other groups, and
dynamic components with a click action (onClick) — and in the walkthrough F
does it to what the engineer has in front. The same command is a button of the
Components toolbar, pressed in while it is on.
"""
from __future__ import annotations

import logging

log = logging.getLogger("ingetrazo.plugins")

__version__ = "1.0"

TEXTS = {
    "es": {
        "menu": "Bisagra", "open": "Abrir", "close": "Cerrar",
        "door_left": "Puerta, bisagra a la izquierda",
        "door_right": "Puerta, bisagra a la derecha",
        "lid": "Tapa", "drawer": "Cajón",
        "slide_left": "Corrediza hacia la izquierda",
        "slide_right": "Corrediza hacia la derecha",
        "axis": "Girar sobre un eje de dos clics…",
        "amount": "Cuánto se abre…", "flip": "Abrir hacia el otro lado",
        "remove": "Quitar la bisagra",
        "degrees": "Ángulo (grados):", "metres": "Recorrido (metros):",
        "click_1": "Bisagra: haz clic en el primer punto del eje (Esc cancela)",
        "click_2": "Bisagra: haz clic en el segundo punto del eje",
        "click_mode": "Interactuar con un clic",
        "click_tip": "Haz clic en puertas y cajones con bisagra o en "
                     "componentes dinámicos para que hagan lo suyo; Esc "
                     "termina",
        "click_on": "Haz clic en lo que quieras abrir, cerrar o accionar "
                    "(Esc termina)",
        "none": "Nada en este modelo se abre ni se acciona: clic derecho en "
                "un grupo ▸ Bisagra",
        "act": "Accionar",
        "problem": "No se pudo hacer: {what}",
        "open_all": "Abrir todo", "close_all": "Cerrar todo",
    },
    "en": {
        "menu": "Hinge", "open": "Open", "close": "Close",
        "door_left": "Door, hinge on the left",
        "door_right": "Door, hinge on the right",
        "lid": "Lid", "drawer": "Drawer",
        "slide_left": "Sliding to the left",
        "slide_right": "Sliding to the right",
        "axis": "Turn about an axis of two clicks…",
        "amount": "How far it opens…", "flip": "Open to the other side",
        "remove": "Remove the hinge",
        "degrees": "Angle (degrees):", "metres": "Travel (metres):",
        "click_1": "Hinge: click the first point of the axis (Esc cancels)",
        "click_2": "Hinge: click the second point of the axis",
        "click_mode": "Interact with a click",
        "click_tip": "Click doors and drawers with a hinge, or dynamic "
                     "components, to make them do what they do; Esc ends",
        "click_on": "Click what you want to open, close or work (Esc ends)",
        "none": "Nothing in this model opens or works: right-click a group "
                "▸ Hinge",
        "act": "Work it",
        "problem": "This could not be done: {what}",
        "open_all": "Open everything", "close_all": "Close everything",
    },
    "ar": {
        "menu": "مفصلة",
        "open": "فتح",
        "close": "إغلاق",
        "door_left": "باب، المفصلة على اليسار",
        "door_right": "باب، المفصلة على اليمين",
        "lid": "غطاء",
        "drawer": "درج",
        "slide_left": "منزلق إلى اليسار",
        "slide_right": "منزلق إلى اليمين",
        "axis": "الدوران حول محور بنقرتين…",
        "amount": "مقدار الفتح…",
        "flip": "الفتح إلى الجهة الأخرى",
        "remove": "إزالة المفصلة",
        "degrees": "الزاوية (درجات):",
        "metres": "المسافة (أمتار):",
        "click_1": "مفصلة: انقر النقطة الأولى من المحور (Esc للإلغاء)",
        "click_2": "مفصلة: انقر النقطة الثانية من المحور",
        "click_mode": "التفاعل بنقرة",
        "click_tip": "انقر الأبواب والأدراج ذات المفصلة أو المكونات الديناميكية لتؤدي عملها؛ Esc للإنهاء",
        "click_on": "انقر ما تريد فتحه أو إغلاقه أو تشغيله (Esc للإنهاء)",
        "none": "لا شيء في هذا النموذج يُفتح أو يعمل: انقر بزر الفأرة الأيمن على مجموعة ▸ مفصلة",
        "act": "تشغيل",
        "problem": "تعذّر التنفيذ: {what}",
        "open_all": "فتح الكل",
        "close_all": "إغلاق الكل",
    },
    "bg": {
        "menu": "Панта",
        "open": "Отваряне",
        "close": "Затваряне",
        "door_left": "Врата, панта отляво",
        "door_right": "Врата, панта отдясно",
        "lid": "Капак",
        "drawer": "Чекмедже",
        "slide_left": "Плъзгане наляво",
        "slide_right": "Плъзгане надясно",
        "axis": "Завъртане около ос с две щраквания…",
        "amount": "Колко се отваря…",
        "flip": "Отваряне на другата страна",
        "remove": "Премахване на пантата",
        "degrees": "Ъгъл (градуси):",
        "metres": "Ход (метри):",
        "click_1": "Панта: щракнете първата точка на оста (Esc отказва)",
        "click_2": "Панта: щракнете втората точка на оста",
        "click_mode": "Взаимодействие с щракване",
        "click_tip": "Щракнете врати и чекмеджета с панта или динамични компоненти, за да заработят; Esc приключва",
        "click_on": "Щракнете това, което искате да отворите, затворите или задействате (Esc приключва)",
        "none": "Нищо в този модел не се отваря и не се задейства: десен клик върху група ▸ Панта",
        "act": "Задействане",
        "problem": "Не можа да се изпълни: {what}",
        "open_all": "Отваряне на всичко",
        "close_all": "Затваряне на всичко",
    },
    "ca": {
        "menu": "Frontissa",
        "open": "Obre",
        "close": "Tanca",
        "door_left": "Porta, frontissa a l'esquerra",
        "door_right": "Porta, frontissa a la dreta",
        "lid": "Tapa",
        "drawer": "Calaix",
        "slide_left": "Corredissa cap a l'esquerra",
        "slide_right": "Corredissa cap a la dreta",
        "axis": "Gira sobre un eix de dos clics…",
        "amount": "Quant s'obre…",
        "flip": "Obre cap a l'altre costat",
        "remove": "Treu la frontissa",
        "degrees": "Angle (graus):",
        "metres": "Recorregut (metres):",
        "click_1": "Frontissa: fes clic al primer punt de l'eix (Esc cancel·la)",
        "click_2": "Frontissa: fes clic al segon punt de l'eix",
        "click_mode": "Interactua amb un clic",
        "click_tip": "Fes clic a portes i calaixos amb frontissa o a components dinàmics perquè facin la seva; Esc acaba",
        "click_on": "Fes clic al que vulguis obrir, tancar o accionar (Esc acaba)",
        "none": "Res d'aquest model s'obre ni s'acciona: clic dret en un grup ▸ Frontissa",
        "act": "Acciona",
        "problem": "No s'ha pogut fer: {what}",
        "open_all": "Obre-ho tot",
        "close_all": "Tanca-ho tot",
    },
    "de": {
        "menu": "Scharnier",
        "open": "Öffnen",
        "close": "Schließen",
        "door_left": "Tür, Scharnier links",
        "door_right": "Tür, Scharnier rechts",
        "lid": "Deckel",
        "drawer": "Schublade",
        "slide_left": "Schiebend nach links",
        "slide_right": "Schiebend nach rechts",
        "axis": "Um eine Achse aus zwei Klicks drehen…",
        "amount": "Wie weit es öffnet…",
        "flip": "Zur anderen Seite öffnen",
        "remove": "Scharnier entfernen",
        "degrees": "Winkel (Grad):",
        "metres": "Weg (Meter):",
        "click_1": "Scharnier: ersten Punkt der Achse anklicken (Esc bricht ab)",
        "click_2": "Scharnier: zweiten Punkt der Achse anklicken",
        "click_mode": "Per Klick interagieren",
        "click_tip": "Türen und Schubladen mit Scharnier oder dynamische Komponenten anklicken, damit sie ihre Aktion ausführen; Esc beendet",
        "click_on": "Klicken Sie, was Sie öffnen, schließen oder betätigen möchten (Esc beendet)",
        "none": "Nichts in diesem Modell lässt sich öffnen oder betätigen: Rechtsklick auf eine Gruppe ▸ Scharnier",
        "act": "Betätigen",
        "problem": "Das ging nicht: {what}",
        "open_all": "Alles öffnen",
        "close_all": "Alles schließen",
    },
    "el": {
        "menu": "Μεντεσές",
        "open": "Άνοιγμα",
        "close": "Κλείσιμο",
        "door_left": "Πόρτα, μεντεσές αριστερά",
        "door_right": "Πόρτα, μεντεσές δεξιά",
        "lid": "Καπάκι",
        "drawer": "Συρτάρι",
        "slide_left": "Συρόμενο προς τα αριστερά",
        "slide_right": "Συρόμενο προς τα δεξιά",
        "axis": "Περιστροφή γύρω από άξονα δύο κλικ…",
        "amount": "Πόσο ανοίγει…",
        "flip": "Άνοιγμα προς την άλλη πλευρά",
        "remove": "Αφαίρεση μεντεσέ",
        "degrees": "Γωνία (μοίρες):",
        "metres": "Διαδρομή (μέτρα):",
        "click_1": "Μεντεσές: κάντε κλικ στο πρώτο σημείο του άξονα (Esc για ακύρωση)",
        "click_2": "Μεντεσές: κάντε κλικ στο δεύτερο σημείο του άξονα",
        "click_mode": "Αλληλεπίδραση με κλικ",
        "click_tip": "Κάντε κλικ σε πόρτες και συρτάρια με μεντεσέ ή σε δυναμικά στοιχεία για να κάνουν τη δουλειά τους· Esc για τέλος",
        "click_on": "Κάντε κλικ σε ό,τι θέλετε να ανοίξετε, να κλείσετε ή να ενεργοποιήσετε (Esc για τέλος)",
        "none": "Τίποτα σε αυτό το μοντέλο δεν ανοίγει ούτε ενεργοποιείται: δεξί κλικ σε ομάδα ▸ Μεντεσές",
        "act": "Ενεργοποίηση",
        "problem": "Δεν ήταν δυνατό: {what}",
        "open_all": "Άνοιγμα όλων",
        "close_all": "Κλείσιμο όλων",
    },
    "eu": {
        "menu": "Gontza",
        "open": "Ireki",
        "close": "Itxi",
        "door_left": "Atea, gontza ezkerrean",
        "door_right": "Atea, gontza eskuinean",
        "lid": "Estalkia",
        "drawer": "Tiradera",
        "slide_left": "Lerragarria ezkerrera",
        "slide_right": "Lerragarria eskuinera",
        "axis": "Bi klikeko ardatz baten inguruan biratu…",
        "amount": "Zenbat irekitzen den…",
        "flip": "Beste aldera ireki",
        "remove": "Kendu gontza",
        "degrees": "Angelua (graduak):",
        "metres": "Ibilbidea (metroak):",
        "click_1": "Gontza: egin klik ardatzaren lehen puntuan (Esc utzi)",
        "click_2": "Gontza: egin klik ardatzaren bigarren puntuan",
        "click_mode": "Klik batez elkarreragin",
        "click_tip": "Egin klik gontzadun ate eta tiraderetan edo osagai dinamikoetan beren lana egin dezaten; Esc amaitu",
        "click_on": "Egin klik ireki, itxi edo eragin nahi duzunean (Esc amaitu)",
        "none": "Eredu honetan ezer ez da irekitzen ez eragiten: eskuineko klik talde batean ▸ Gontza",
        "act": "Eragin",
        "problem": "Ezin izan da egin: {what}",
        "open_all": "Ireki dena",
        "close_all": "Itxi dena",
    },
    "fr": {
        "menu": "Charnière",
        "open": "Ouvrir",
        "close": "Fermer",
        "door_left": "Porte, charnière à gauche",
        "door_right": "Porte, charnière à droite",
        "lid": "Couvercle",
        "drawer": "Tiroir",
        "slide_left": "Coulissant vers la gauche",
        "slide_right": "Coulissant vers la droite",
        "axis": "Tourner autour d'un axe en deux clics…",
        "amount": "Ouverture…",
        "flip": "Ouvrir de l'autre côté",
        "remove": "Retirer la charnière",
        "degrees": "Angle (degrés) :",
        "metres": "Course (mètres) :",
        "click_1": "Charnière : cliquez le premier point de l'axe (Échap annule)",
        "click_2": "Charnière : cliquez le second point de l'axe",
        "click_mode": "Interagir d'un clic",
        "click_tip": "Cliquez les portes et tiroirs à charnière ou les composants dynamiques pour qu'ils s'animent ; Échap termine",
        "click_on": "Cliquez ce que vous voulez ouvrir, fermer ou actionner (Échap termine)",
        "none": "Rien dans ce modèle ne s'ouvre ni ne s'actionne : clic droit sur un groupe ▸ Charnière",
        "act": "Actionner",
        "problem": "Impossible : {what}",
        "open_all": "Tout ouvrir",
        "close_all": "Tout fermer",
    },
    "id": {
        "menu": "Engsel",
        "open": "Buka",
        "close": "Tutup",
        "door_left": "Pintu, engsel di kiri",
        "door_right": "Pintu, engsel di kanan",
        "lid": "Tutup atas",
        "drawer": "Laci",
        "slide_left": "Geser ke kiri",
        "slide_right": "Geser ke kanan",
        "axis": "Putar pada sumbu dua klik…",
        "amount": "Seberapa jauh terbuka…",
        "flip": "Buka ke sisi lain",
        "remove": "Hapus engsel",
        "degrees": "Sudut (derajat):",
        "metres": "Jarak gerak (meter):",
        "click_1": "Engsel: klik titik pertama sumbu (Esc membatalkan)",
        "click_2": "Engsel: klik titik kedua sumbu",
        "click_mode": "Interaksi dengan klik",
        "click_tip": "Klik pintu dan laci berengsel atau komponen dinamis agar bekerja; Esc mengakhiri",
        "click_on": "Klik yang ingin Anda buka, tutup, atau jalankan (Esc mengakhiri)",
        "none": "Tidak ada yang bisa dibuka atau dijalankan di model ini: klik kanan grup ▸ Engsel",
        "act": "Jalankan",
        "problem": "Tidak dapat dilakukan: {what}",
        "open_all": "Buka semua",
        "close_all": "Tutup semua",
    },
    "it": {
        "menu": "Cerniera",
        "open": "Apri",
        "close": "Chiudi",
        "door_left": "Porta, cerniera a sinistra",
        "door_right": "Porta, cerniera a destra",
        "lid": "Coperchio",
        "drawer": "Cassetto",
        "slide_left": "Scorrevole a sinistra",
        "slide_right": "Scorrevole a destra",
        "axis": "Ruota su un asse di due clic…",
        "amount": "Quanto si apre…",
        "flip": "Apri dall'altro lato",
        "remove": "Rimuovi la cerniera",
        "degrees": "Angolo (gradi):",
        "metres": "Corsa (metri):",
        "click_1": "Cerniera: fai clic sul primo punto dell'asse (Esc annulla)",
        "click_2": "Cerniera: fai clic sul secondo punto dell'asse",
        "click_mode": "Interagisci con un clic",
        "click_tip": "Fai clic su porte e cassetti con cerniera o su componenti dinamici perché facciano il loro lavoro; Esc termina",
        "click_on": "Fai clic su ciò che vuoi aprire, chiudere o azionare (Esc termina)",
        "none": "Niente in questo modello si apre o si aziona: clic destro su un gruppo ▸ Cerniera",
        "act": "Aziona",
        "problem": "Impossibile: {what}",
        "open_all": "Apri tutto",
        "close_all": "Chiudi tutto",
    },
    "ja": {
        "menu": "ヒンジ",
        "open": "開く",
        "close": "閉じる",
        "door_left": "ドア、左ヒンジ",
        "door_right": "ドア、右ヒンジ",
        "lid": "蓋",
        "drawer": "引き出し",
        "slide_left": "左へスライド",
        "slide_right": "右へスライド",
        "axis": "2 クリックの軸で回転…",
        "amount": "開く量…",
        "flip": "反対側に開く",
        "remove": "ヒンジを取り除く",
        "degrees": "角度 (度):",
        "metres": "移動量 (m):",
        "click_1": "ヒンジ: 軸の 1 点目をクリック (Esc でキャンセル)",
        "click_2": "ヒンジ: 軸の 2 点目をクリック",
        "click_mode": "クリックで操作",
        "click_tip": "ヒンジ付きのドアや引き出し、ダイナミックコンポーネントをクリックすると動きます。Esc で終了",
        "click_on": "開く・閉じる・動かすものをクリック (Esc で終了)",
        "none": "このモデルには開くものも動くものもありません: グループを右クリック ▸ ヒンジ",
        "act": "動かす",
        "problem": "実行できませんでした: {what}",
        "open_all": "すべて開く",
        "close_all": "すべて閉じる",
    },
    "ko": {
        "menu": "경첩",
        "open": "열기",
        "close": "닫기",
        "door_left": "문, 왼쪽 경첩",
        "door_right": "문, 오른쪽 경첩",
        "lid": "뚜껑",
        "drawer": "서랍",
        "slide_left": "왼쪽으로 미닫이",
        "slide_right": "오른쪽으로 미닫이",
        "axis": "두 번 클릭한 축으로 회전…",
        "amount": "열리는 정도…",
        "flip": "반대쪽으로 열기",
        "remove": "경첩 빼기",
        "degrees": "각도 (도):",
        "metres": "이동 거리 (m):",
        "click_1": "경첩: 축의 첫 번째 점을 클릭 (Esc 취소)",
        "click_2": "경첩: 축의 두 번째 점을 클릭",
        "click_mode": "클릭으로 조작",
        "click_tip": "경첩이 있는 문과 서랍 또는 동적 컴포넌트를 클릭하면 동작합니다. Esc 종료",
        "click_on": "열거나 닫거나 작동할 것을 클릭 (Esc 종료)",
        "none": "이 모델에는 열리거나 작동하는 것이 없습니다: 그룹을 오른쪽 클릭 ▸ 경첩",
        "act": "작동",
        "problem": "실행할 수 없음: {what}",
        "open_all": "모두 열기",
        "close_all": "모두 닫기",
    },
    "lo": {
        "menu": "ບານພັບ",
        "open": "ເປີດ",
        "close": "ປິດ",
        "door_left": "ປະຕູ, ບານພັບຢູ່ເບື້ອງຊ້າຍ",
        "door_right": "ປະຕູ, ບານພັບຢູ່ເບື້ອງຂວາ",
        "lid": "ຝາ",
        "drawer": "ລິ້ນຊັກ",
        "slide_left": "ເລື່ອນໄປທາງຊ້າຍ",
        "slide_right": "ເລື່ອນໄປທາງຂວາ",
        "axis": "ໝຸນອ້ອມແກນສອງຄລິກ…",
        "amount": "ເປີດຫຼາຍປານໃດ…",
        "flip": "ເປີດໄປອີກດ້ານ",
        "remove": "ເອົາບານພັບອອກ",
        "degrees": "ມຸມ (ອົງສາ):",
        "metres": "ໄລຍະເລື່ອນ (ແມັດ):",
        "click_1": "ບານພັບ: ຄລິກຈຸດທຳອິດຂອງແກນ (Esc ຍົກເລີກ)",
        "click_2": "ບານພັບ: ຄລິກຈຸດທີສອງຂອງແກນ",
        "click_mode": "ໂຕ້ຕອບດ້ວຍການຄລິກ",
        "click_tip": "ຄລິກປະຕູ ແລະ ລິ້ນຊັກທີ່ມີບານພັບ ຫຼື ອົງປະກອບໄດນາມິກ ເພື່ອໃຫ້ມັນເຮັດວຽກ; Esc ສິ້ນສຸດ",
        "click_on": "ຄລິກສິ່ງທີ່ຕ້ອງການເປີດ, ປິດ ຫຼື ສັ່ງງານ (Esc ສິ້ນສຸດ)",
        "none": "ບໍ່ມີຫຍັງໃນແບບຈຳລອງນີ້ເປີດ ຫຼື ສັ່ງງານໄດ້: ຄລິກຂວາທີ່ກຸ່ມ ▸ ບານພັບ",
        "act": "ສັ່ງງານ",
        "problem": "ເຮັດບໍ່ໄດ້: {what}",
        "open_all": "ເປີດທັງໝົດ",
        "close_all": "ປິດທັງໝົດ",
    },
    "mk": {
        "menu": "Шарка",
        "open": "Отвори",
        "close": "Затвори",
        "door_left": "Врата, шарка лево",
        "door_right": "Врата, шарка десно",
        "lid": "Капак",
        "drawer": "Фиока",
        "slide_left": "Лизгачки налево",
        "slide_right": "Лизгачки надесно",
        "axis": "Ротирај околу оска од два клика…",
        "amount": "Колку се отвора…",
        "flip": "Отвори на другата страна",
        "remove": "Отстрани ја шарката",
        "degrees": "Агол (степени):",
        "metres": "Од (метри):",
        "click_1": "Шарка: кликнете ја првата точка од оската (Esc откажува)",
        "click_2": "Шарка: кликнете ја втората точка од оската",
        "click_mode": "Интеракција со клик",
        "click_tip": "Кликнете врати и фиоки со шарка или динамички компоненти за да ја направат својата работа; Esc завршува",
        "click_on": "Кликнете го она што сакате да го отворите, затворите или активирате (Esc завршува)",
        "none": "Ништо во овој модел не се отвора ниту активира: десен клик на група ▸ Шарка",
        "act": "Активирај",
        "problem": "Не можеше да се направи: {what}",
        "open_all": "Отвори сè",
        "close_all": "Затвори сè",
    },
    "pl": {
        "menu": "Zawias",
        "open": "Otwórz",
        "close": "Zamknij",
        "door_left": "Drzwi, zawias po lewej",
        "door_right": "Drzwi, zawias po prawej",
        "lid": "Pokrywa",
        "drawer": "Szuflada",
        "slide_left": "Przesuwne w lewo",
        "slide_right": "Przesuwne w prawo",
        "axis": "Obrót wokół osi z dwóch kliknięć…",
        "amount": "Jak szeroko się otwiera…",
        "flip": "Otwieraj w drugą stronę",
        "remove": "Usuń zawias",
        "degrees": "Kąt (stopnie):",
        "metres": "Przesuw (metry):",
        "click_1": "Zawias: kliknij pierwszy punkt osi (Esc anuluje)",
        "click_2": "Zawias: kliknij drugi punkt osi",
        "click_mode": "Interakcja kliknięciem",
        "click_tip": "Klikaj drzwi i szuflady z zawiasem lub komponenty dynamiczne, aby zadziałały; Esc kończy",
        "click_on": "Kliknij to, co chcesz otworzyć, zamknąć lub uruchomić (Esc kończy)",
        "none": "Nic w tym modelu się nie otwiera ani nie działa: prawy klik na grupie ▸ Zawias",
        "act": "Uruchom",
        "problem": "Nie udało się: {what}",
        "open_all": "Otwórz wszystko",
        "close_all": "Zamknij wszystko",
    },
    "pt-BR": {
        "menu": "Dobradiça",
        "open": "Abrir",
        "close": "Fechar",
        "door_left": "Porta, dobradiça à esquerda",
        "door_right": "Porta, dobradiça à direita",
        "lid": "Tampa",
        "drawer": "Gaveta",
        "slide_left": "Corrediça para a esquerda",
        "slide_right": "Corrediça para a direita",
        "axis": "Girar em torno de um eixo de dois cliques…",
        "amount": "Quanto abre…",
        "flip": "Abrir para o outro lado",
        "remove": "Remover a dobradiça",
        "degrees": "Ângulo (graus):",
        "metres": "Curso (metros):",
        "click_1": "Dobradiça: clique no primeiro ponto do eixo (Esc cancela)",
        "click_2": "Dobradiça: clique no segundo ponto do eixo",
        "click_mode": "Interagir com um clique",
        "click_tip": "Clique em portas e gavetas com dobradiça ou em componentes dinâmicos para que façam o que fazem; Esc encerra",
        "click_on": "Clique no que quiser abrir, fechar ou acionar (Esc encerra)",
        "none": "Nada neste modelo abre nem é acionado: clique direito em um grupo ▸ Dobradiça",
        "act": "Acionar",
        "problem": "Não foi possível: {what}",
        "open_all": "Abrir tudo",
        "close_all": "Fechar tudo",
    },
    "ro": {
        "menu": "Balama",
        "open": "Deschide",
        "close": "Închide",
        "door_left": "Ușă, balama la stânga",
        "door_right": "Ușă, balama la dreapta",
        "lid": "Capac",
        "drawer": "Sertar",
        "slide_left": "Glisantă spre stânga",
        "slide_right": "Glisantă spre dreapta",
        "axis": "Rotire în jurul unei axe din două clicuri…",
        "amount": "Cât se deschide…",
        "flip": "Deschide în partea cealaltă",
        "remove": "Elimină balamaua",
        "degrees": "Unghi (grade):",
        "metres": "Cursă (metri):",
        "click_1": "Balama: faceți clic pe primul punct al axei (Esc anulează)",
        "click_2": "Balama: faceți clic pe al doilea punct al axei",
        "click_mode": "Interacțiune cu un clic",
        "click_tip": "Faceți clic pe uși și sertare cu balama sau pe componente dinamice ca să-și facă treaba; Esc încheie",
        "click_on": "Faceți clic pe ce vreți să deschideți, închideți sau acționați (Esc încheie)",
        "none": "Nimic din acest model nu se deschide și nu se acționează: clic dreapta pe un grup ▸ Balama",
        "act": "Acționează",
        "problem": "Nu s-a putut: {what}",
        "open_all": "Deschide tot",
        "close_all": "Închide tot",
    },
    "ru": {
        "menu": "Петля",
        "open": "Открыть",
        "close": "Закрыть",
        "door_left": "Дверь, петля слева",
        "door_right": "Дверь, петля справа",
        "lid": "Крышка",
        "drawer": "Ящик",
        "slide_left": "Сдвижная влево",
        "slide_right": "Сдвижная вправо",
        "axis": "Вращать вокруг оси по двум щелчкам…",
        "amount": "Насколько открывается…",
        "flip": "Открывать в другую сторону",
        "remove": "Убрать петлю",
        "degrees": "Угол (градусы):",
        "metres": "Ход (метры):",
        "click_1": "Петля: щёлкните первую точку оси (Esc — отмена)",
        "click_2": "Петля: щёлкните вторую точку оси",
        "click_mode": "Взаимодействие щелчком",
        "click_tip": "Щёлкайте двери и ящики с петлёй или динамические компоненты, чтобы они сработали; Esc — выход",
        "click_on": "Щёлкните то, что хотите открыть, закрыть или привести в действие (Esc — выход)",
        "none": "В этой модели ничего не открывается и не срабатывает: правый щелчок по группе ▸ Петля",
        "act": "Привести в действие",
        "problem": "Не удалось: {what}",
        "open_all": "Открыть всё",
        "close_all": "Закрыть всё",
    },
    "sr": {
        "menu": "Шарка",
        "open": "Отвори",
        "close": "Затвори",
        "door_left": "Врата, шарка лево",
        "door_right": "Врата, шарка десно",
        "lid": "Поклопац",
        "drawer": "Фиока",
        "slide_left": "Клизна улево",
        "slide_right": "Клизна удесно",
        "axis": "Ротирај око осе од два клика…",
        "amount": "Колико се отвара…",
        "flip": "Отварај на другу страну",
        "remove": "Уклони шарку",
        "degrees": "Угао (степени):",
        "metres": "Ход (метри):",
        "click_1": "Шарка: кликните прву тачку осе (Esc отказује)",
        "click_2": "Шарка: кликните другу тачку осе",
        "click_mode": "Интеракција кликом",
        "click_tip": "Кликните врата и фиоке са шарком или динамичке компоненте да ураде своје; Esc завршава",
        "click_on": "Кликните оно што желите да отворите, затворите или покренете (Esc завршава)",
        "none": "Ништа у овом моделу се не отвара нити покреће: десни клик на групу ▸ Шарка",
        "act": "Покрени",
        "problem": "Није могло да се уради: {what}",
        "open_all": "Отвори све",
        "close_all": "Затвори све",
    },
    "th": {
        "menu": "บานพับ",
        "open": "เปิด",
        "close": "ปิด",
        "door_left": "ประตู บานพับด้านซ้าย",
        "door_right": "ประตู บานพับด้านขวา",
        "lid": "ฝา",
        "drawer": "ลิ้นชัก",
        "slide_left": "บานเลื่อนไปทางซ้าย",
        "slide_right": "บานเลื่อนไปทางขวา",
        "axis": "หมุนรอบแกนจากสองคลิก…",
        "amount": "เปิดได้แค่ไหน…",
        "flip": "เปิดไปอีกด้าน",
        "remove": "นำบานพับออก",
        "degrees": "มุม (องศา):",
        "metres": "ระยะเลื่อน (เมตร):",
        "click_1": "บานพับ: คลิกจุดแรกของแกน (Esc ยกเลิก)",
        "click_2": "บานพับ: คลิกจุดที่สองของแกน",
        "click_mode": "โต้ตอบด้วยการคลิก",
        "click_tip": "คลิกประตูและลิ้นชักที่มีบานพับ หรือคอมโพเนนต์ไดนามิก ให้ทำงาน; Esc จบ",
        "click_on": "คลิกสิ่งที่ต้องการเปิด ปิด หรือสั่งงาน (Esc จบ)",
        "none": "ไม่มีสิ่งใดในโมเดลนี้ที่เปิดหรือสั่งงานได้: คลิกขวาที่กลุ่ม ▸ บานพับ",
        "act": "สั่งงาน",
        "problem": "ทำไม่ได้: {what}",
        "open_all": "เปิดทั้งหมด",
        "close_all": "ปิดทั้งหมด",
    },
    "tr": {
        "menu": "Menteşe",
        "open": "Aç",
        "close": "Kapat",
        "door_left": "Kapı, menteşe solda",
        "door_right": "Kapı, menteşe sağda",
        "lid": "Kapak",
        "drawer": "Çekmece",
        "slide_left": "Sola sürgülü",
        "slide_right": "Sağa sürgülü",
        "axis": "İki tıklamalık bir eksen etrafında döndür…",
        "amount": "Ne kadar açılır…",
        "flip": "Diğer tarafa aç",
        "remove": "Menteşeyi çıkar",
        "degrees": "Açı (derece):",
        "metres": "Hareket (metre):",
        "click_1": "Menteşe: eksenin ilk noktasına tıklayın (Esc iptal eder)",
        "click_2": "Menteşe: eksenin ikinci noktasına tıklayın",
        "click_mode": "Tıklayarak etkileşim",
        "click_tip": "Menteşeli kapı ve çekmecelere ya da dinamik bileşenlere tıklayın, işlerini yapsınlar; Esc bitirir",
        "click_on": "Açmak, kapatmak veya çalıştırmak istediğiniz şeye tıklayın (Esc bitirir)",
        "none": "Bu modelde açılan veya çalışan bir şey yok: bir gruba sağ tıklayın ▸ Menteşe",
        "act": "Çalıştır",
        "problem": "Yapılamadı: {what}",
        "open_all": "Tümünü aç",
        "close_all": "Tümünü kapat",
    },
    "uk": {
        "menu": "Завіса",
        "open": "Відкрити",
        "close": "Закрити",
        "door_left": "Двері, завіса ліворуч",
        "door_right": "Двері, завіса праворуч",
        "lid": "Кришка",
        "drawer": "Шухляда",
        "slide_left": "Розсувна ліворуч",
        "slide_right": "Розсувна праворуч",
        "axis": "Обертати навколо осі з двох клацань…",
        "amount": "Наскільки відкривається…",
        "flip": "Відкривати в інший бік",
        "remove": "Прибрати завісу",
        "degrees": "Кут (градуси):",
        "metres": "Хід (метри):",
        "click_1": "Завіса: клацніть першу точку осі (Esc — скасувати)",
        "click_2": "Завіса: клацніть другу точку осі",
        "click_mode": "Взаємодія клацанням",
        "click_tip": "Клацайте двері й шухляди із завісою або динамічні компоненти, щоб вони спрацювали; Esc — вихід",
        "click_on": "Клацніть те, що хочете відкрити, закрити або привести в дію (Esc — вихід)",
        "none": "У цій моделі нічого не відкривається і не спрацьовує: правий клік на групі ▸ Завіса",
        "act": "Привести в дію",
        "problem": "Не вдалося: {what}",
        "open_all": "Відкрити все",
        "close_all": "Закрити все",
    },
    "vi": {
        "menu": "Bản lề",
        "open": "Mở",
        "close": "Đóng",
        "door_left": "Cửa, bản lề bên trái",
        "door_right": "Cửa, bản lề bên phải",
        "lid": "Nắp",
        "drawer": "Ngăn kéo",
        "slide_left": "Trượt sang trái",
        "slide_right": "Trượt sang phải",
        "axis": "Xoay quanh trục hai lần nhấp…",
        "amount": "Mở bao nhiêu…",
        "flip": "Mở về phía bên kia",
        "remove": "Gỡ bỏ bản lề",
        "degrees": "Góc (độ):",
        "metres": "Hành trình (mét):",
        "click_1": "Bản lề: nhấp điểm thứ nhất của trục (Esc để hủy)",
        "click_2": "Bản lề: nhấp điểm thứ hai của trục",
        "click_mode": "Tương tác bằng một lần nhấp",
        "click_tip": "Nhấp vào cửa và ngăn kéo có bản lề hoặc thành phần động để chúng hoạt động; Esc để kết thúc",
        "click_on": "Nhấp vào thứ bạn muốn mở, đóng hoặc kích hoạt (Esc để kết thúc)",
        "none": "Không có gì trong mô hình này mở hoặc hoạt động được: nhấp chuột phải vào nhóm ▸ Bản lề",
        "act": "Kích hoạt",
        "problem": "Không thực hiện được: {what}",
        "open_all": "Mở tất cả",
        "close_all": "Đóng tất cả",
    },
    "zh-CN": {
        "menu": "铰链",
        "open": "打开",
        "close": "关闭",
        "door_left": "门，铰链在左",
        "door_right": "门，铰链在右",
        "lid": "盖子",
        "drawer": "抽屉",
        "slide_left": "向左推拉",
        "slide_right": "向右推拉",
        "axis": "绕两次单击定义的轴旋转…",
        "amount": "打开幅度…",
        "flip": "向另一侧打开",
        "remove": "移除铰链",
        "degrees": "角度（度）：",
        "metres": "行程（米）：",
        "click_1": "铰链：单击轴的第一个点（Esc 取消）",
        "click_2": "铰链：单击轴的第二个点",
        "click_mode": "单击交互",
        "click_tip": "单击带铰链的门和抽屉或动态组件，让它们动作；Esc 结束",
        "click_on": "单击要打开、关闭或操作的对象（Esc 结束）",
        "none": "此模型中没有可打开或操作的对象：右键单击组 ▸ 铰链",
        "act": "操作",
        "problem": "无法完成：{what}",
        "open_all": "全部打开",
        "close_all": "全部关闭",
    },
    "zh-TW": {
        "menu": "鉸鏈",
        "open": "開啟",
        "close": "關閉",
        "door_left": "門，鉸鏈在左",
        "door_right": "門，鉸鏈在右",
        "lid": "蓋子",
        "drawer": "抽屜",
        "slide_left": "向左滑動",
        "slide_right": "向右滑動",
        "axis": "繞兩次點選定義的軸旋轉…",
        "amount": "開啟幅度…",
        "flip": "向另一側開啟",
        "remove": "移除鉸鏈",
        "degrees": "角度（度）：",
        "metres": "行程（公尺）：",
        "click_1": "鉸鏈：點選軸的第一個點（Esc 取消）",
        "click_2": "鉸鏈：點選軸的第二個點",
        "click_mode": "點選互動",
        "click_tip": "點選有鉸鏈的門和抽屜或動態元件，讓它們動作；Esc 結束",
        "click_on": "點選要開啟、關閉或操作的物件（Esc 結束）",
        "none": "此模型中沒有可開啟或操作的物件：在群組上按右鍵 ▸ 鉸鏈",
        "act": "操作",
        "problem": "無法完成：{what}",
        "open_all": "全部開啟",
        "close_all": "全部關閉",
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


class Hinges:
    def __init__(self, app) -> None:
        self.app = app
        self.t = texts()
        self.swing = None
        self.session = None
        self.click_action = None    # «Interact with a click», menu and button

    # ---- opening ---------------------------------------------------------
    def _run(self, command) -> None:
        vp = self.app.viewport
        if command is None or not vp.history.execute(command):
            return
        vp.notify_scene_changed()
        vp.update()

    def toggle(self, groups, *, animate: bool = True) -> None:
        from core.hinges import hinge_of, toggle_command
        from views.swing import Swing
        groups = [g for g in groups if hinge_of(g) is not None]
        if not groups:
            return
        if self.swing is not None and not self.swing.over:
            self.swing.finish()

        def commit(gs):
            self._run(toggle_command(gs))
        vp = self.app.viewport
        if animate and len(groups) == 1 and getattr(vp, "_gl", None) is not None:
            self.swing = Swing(vp, groups[0], commit)
        else:
            commit(groups)

    def act(self, path, *, animate: bool = True) -> None:
        """What the piece at the end of ``path`` does, in one undo step."""
        from core.interact import path_again
        from views.interact import start
        if self.swing is not None and not self.swing.over:
            self.swing.finish()
        # A dynamic component is another object once it has worked, shown
        # moving or not.
        path = path_again(self.app.scene, path)
        if path is None:
            return
        self.swing, click = start(self.app.viewport, path, self._run,
                                  animate=animate)
        if click is None:
            return
        if click.problems:
            self._say(self.t["problem"].format(what="; ".join(click.problems)))
        for scene in click.scenes:
            self._show_scene(scene)

    def _show_scene(self, which) -> None:
        """A scene by its name, or its number from 1."""
        views = list(self.app.scene.saved_views or ())
        text = str(which).strip()
        for i, v in enumerate(views):
            if str(getattr(v, "name", "")).lower() == text.lower():
                break
        else:
            try:
                i = int(float(text)) - 1
            except (ValueError, OverflowError):
                return
        tray = getattr(self.app.window, "tray", None)
        if tray is not None and 0 <= i < len(views):
            tray.scenes.show_view(views[i])

    def all(self) -> list:
        """The paths of every piece with a hinge, at any depth."""
        from core.interact import acting_paths
        return acting_paths(self.app.scene, "hinge")

    def set_all(self, is_open: bool) -> None:
        from core.hinges import hinge_of
        from core.interact import toggle_command
        paths = self.all()
        todo = [p for p in paths if hinge_of(p[-1])["open"] != is_open]
        if self.swing is not None and not self.swing.over:
            self.swing.finish()
        if todo:
            self._run(toggle_command(todo))
        elif not paths:
            self._say(self.t["none"])

    # ---- making one ------------------------------------------------------------
    def give(self, groups, what) -> None:
        from core.hinges import guess_hinge, set_hinge_command
        e = self.app.viewport.camera.eye()
        out = []
        for g in groups:
            try:
                out.append((g, guess_hinge(g, what, (e.x(), e.y(), e.z()))))
            except ValueError:
                continue
        if out:
            self._run(set_hinge_command(out))
            if len(out) == 1:
                self.toggle([out[0][0]])        # shows what it will do

    def remove(self, groups) -> None:
        from core.hinges import set_hinge_command
        self._run(set_hinge_command([(g, None) for g in groups]))

    def change(self, group, amount: float) -> None:
        """Another amount (negative: to the other side). An open piece is
        taken from where it was closed, in the same undo step."""
        from core.hinges import (hinge_of, set_hinge_command, toggle_command)
        from core.history import SnapshotImport
        h = hinge_of(group)
        if h is None or abs(amount) < 1e-6:
            return
        if not h["open"]:
            self._run(set_hinge_command([(group, {**h, "amount": amount})]))
            return
        history = self.app.viewport.history

        def mutate(scene):
            toggle_command([group]).do(scene)
            shut = hinge_of(group)
            set_hinge_command([(group, {**shut, "amount": amount})]).do(scene)
            toggle_command([group]).do(scene)
        self._run(SnapshotImport(mutate, history))

    def ask_amount(self, group) -> None:
        from PySide6.QtWidgets import QInputDialog
        from core.hinges import hinge_of
        h = hinge_of(group)
        if h is None:
            return
        turn = h["kind"] == "turn"
        value, ok = QInputDialog.getDouble(
            self.app.window, self.t["menu"],
            self.t["degrees" if turn else "metres"], abs(h["amount"]),
            1.0 if turn else 0.01, 360.0 if turn else 100.0,
            0 if turn else 3)
        if ok:
            self.change(group, value if h["amount"] > 0 else -value)

    def two_clicks(self, group) -> None:
        self.session = self.app.start_session(AxisClicks(self, group))
        self._say(self.t["click_1"])

    def click_mode(self) -> None:
        from core.interact import acting_paths
        if not acting_paths(self.app.scene):
            self._say(self.t["none"])
            return
        self.session = self.app.start_session(ClickToOpen(self))
        self._say(self.t["click_on"])
        self._show_click_mode()

    def clicking(self) -> bool:
        """Whether «Interact with a click» is on."""
        s = self.session
        return s is not None and s.active and isinstance(s.handler,
                                                         ClickToOpen)

    def switch_click_mode(self) -> None:
        """The menu entry and the button: on, and off when it was on."""
        if self.clicking():
            self.session.end()
        else:
            self.click_mode()
        # Qt has flipped the check by itself, also with nothing to open.
        self._show_click_mode()

    def _show_click_mode(self) -> None:
        if self.click_action is None:
            return
        try:
            self.click_action.setChecked(self.clicking())
        except RuntimeError:            # the window is going away
            pass

    def _say(self, text) -> None:
        bar = getattr(self.app.window, "statusBar", None)
        if bar is not None:
            bar().showMessage(text, 8000)

    # ---- the right-click menu ---------------------------------------------------
    def context_menu(self, menu, selection) -> None:
        from PySide6.QtCore import QTimer
        from core.hinges import KINDS, hinge_of
        from core.interact import action_of, path_to
        groups = [g for g in selection if hasattr(g, "mesh")
                  and hasattr(g, "ext") and not getattr(g, "locked", False)
                  and not getattr(g, "billboard", False)]
        if not groups or len(groups) != len(selection):
            return
        t = self.t

        def entry(where, text, fn):
            where.addAction(text).triggered.connect(
                lambda _c=False: QTimer.singleShot(0, fn))
        if len(groups) == 1 and action_of(groups[0]) == "click":
            # The action comes first: it is what one right-clicks it for.
            path = path_to(self.app.scene, groups[0])
            if path is not None:
                entry(menu, t["act"], lambda: self.act(path))
        sub = menu.addMenu(t["menu"])
        hinged = [g for g in groups if hinge_of(g) is not None]
        stands_open = any(hinge_of(g)["open"] for g in hinged)
        if hinged:
            same = [g for g in hinged if hinge_of(g)["open"] == stands_open]
            entry(sub, t["close" if stands_open else "open"],
                  lambda: self.toggle(same))
            sub.addSeparator()
        # A piece that stands open has no «closed» to measure a new hinge
        # from: close it first.
        if not stands_open:
            for what in KINDS:
                entry(sub, t[what], lambda w=what: self.give(groups, w))
            if len(groups) == 1:
                entry(sub, t["axis"], lambda: self.two_clicks(groups[0]))
        if hinged:
            sub.addSeparator()
            if len(hinged) == 1:
                g = hinged[0]
                entry(sub, t["amount"], lambda: self.ask_amount(g))
                entry(sub, t["flip"],
                      lambda: self.change(g, -hinge_of(g)["amount"]))
            entry(sub, t["remove"], lambda: self.remove(hinged))


class ClickToOpen:
    """The session of «Open and close with a click»."""

    def __init__(self, hinges) -> None:
        self.h = hinges
        self.last = None                # (x, y, path) of the last click

    def on_mouse(self, kind, x, y, button, _modifiers) -> bool:
        from PySide6.QtCore import Qt
        if button != Qt.LeftButton or kind not in ("press", "double"):
            return kind != "move" and button == Qt.LeftButton
        from views.interact import path_at
        path = path_at(self.h.app.viewport, x, y)
        moving = self.h.swing is not None and not self.h.swing.over
        if path is None and moving and self.last is not None \
                and abs(x - self.last[0]) + abs(y - self.last[1]) < 8:
            # Clicked again while it moves: it is out of the model, so
            # nothing is found where it was.
            path = self.last[2]
        self.last = None if path is None else (x, y, path)
        if path is not None:
            self.h.act(path)
        return True

    def on_end(self, _reason) -> None:
        self.h._show_click_mode()


class AxisClicks:
    """The session that takes an axis from two clicks, with the snaps."""

    def __init__(self, hinges, group) -> None:
        self.h, self.group = hinges, group
        self.first = None
        self.session = None

    def on_mouse(self, kind, x, y, button, modifiers) -> bool:
        from PySide6.QtCore import Qt
        if button != Qt.LeftButton:
            return False
        if kind != "press":
            return True
        snap = self.h.app.viewport._snap_at(x, y, modifiers)
        if snap is None:
            return True
        p = snap.point
        if self.first is None:
            self.first = p
            self.h._say(self.h.t["click_2"])
            return True
        axis = p - self.first
        if axis.length() < 1e-6:
            return True
        from core.hinges import DOOR_DEG, make_hinge, set_hinge_command
        record = make_hinge(self.group, "turn", (p.x(), p.y(), p.z()),
                            (axis.x(), axis.y(), axis.z()), DOOR_DEG)
        self.h.session.end()
        self.h._run(set_hinge_command([(self.group, record)]))
        self.h.toggle([self.group])
        return True


def setup(app) -> None:
    ext = Hinges(app)
    t = ext.t
    app.add_context_menu(ext.context_menu)
    menu = app.add_menu(t["menu"])
    if menu is not None:
        act = menu.addAction(t["click_mode"])
        act.setStatusTip(t["click_tip"])
        act.setCheckable(True)
        act.triggered.connect(lambda _c=False: ext.switch_click_mode())
        ext.click_action = act
        # The same action, so the menu and the button never disagree. An
        # older IngeTrazo has no place for it and keeps the menu entry.
        bar = getattr(getattr(app, "window", None), "components_toolbar", None)
        if hasattr(bar, "add_interact"):
            bar.add_interact(act)
        menu.addAction(t["open_all"]).triggered.connect(
            lambda _c=False: ext.set_all(True))
        menu.addAction(t["close_all"]).triggered.connect(
            lambda _c=False: ext.set_all(False))
    app._hinges = ext
