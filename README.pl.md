# Mycelial Orchestra

[English](README.md) · **Polski**

Oprogramowanie do eksperymentu, w którym człowiek gra na gitarze albo pianinie do
grzybni boczniaka, jej sygnał napięciowy zamienia się w muzykę w tej samej
tonacji, a AI uczy się reakcji tej konkretnej próbki i dobiera kolejne frazy. Obok żywej grzybni mierzymy zabitą
grzybnię i samo podłoże, żeby dało się odróżnić reakcję grzyba od reakcji
elektroniki.

**Wszystko działa bez sprzętu.** Symulator grzybni pozwala przejść cały
eksperyment, analizę, statystykę i muzykę na samym laptopie:

```bash
pip install -e ".[dev]"
myco selftest                 # sprawdza cały łańcuch, kilka sekund
myco panel --simulate         # panel na żywo w przeglądarce, tura w 20 s
myco demo --out out/demo      # 2 dni po 12 tur, raport + MIDI + WAV
```

![Panel na żywo: świecąca grzybnia, wykresy napięcia i fraza nagrana przed chwilą na gitarze](docs/images/panel.jpg)

## Spis treści

- [Co to robi](#co-to-robi)
- [Szybki start](#szybki-start)
- [Polecenia](#polecenia)
- [Panel na żywo](#panel-na-żywo)
- [Granie na instrumencie](#granie-na-instrumencie)
- [Strażnik eksperymentu](#strażnik-eksperymentu)
- [Grzybowe ucho](#grzybowe-ucho)
- [Co polubiła grzybnia](#co-polubiła-grzybnia)
- [Jak wygląda jedna tura](#jak-wygląda-jedna-tura)
- [Jak liczymy odpowiedź](#jak-liczymy-odpowiedź)
- [Jak działa AI](#jak-działa-ai)
- [Co pokazuje raport](#co-pokazuje-raport)
- [Sprzęt i firmware](#sprzęt-i-firmware)
- [Bezpieczeństwo elektryczne](#bezpieczeństwo-elektryczne)
- [Bezpieczeństwo biologiczne](#bezpieczeństwo-biologiczne)
- [Założenia i czego ten kod nie wie](#założenia-i-czego-ten-kod-nie-wie)
- [Struktura repozytorium](#struktura-repozytorium)
- [Rozwój](#rozwój)

## Co to robi

| Część | Moduł | Opis |
|-------|-------|------|
| Akwizycja | `devices/` | ESP32 + 4× ADS1115 przez USB albo Wi-Fi, albo symulator |
| Zapis | `recording.py` | katalog sesji: sygnał w CSV, tury i zdarzenia w JSONL, metadane w JSON |
| Analiza | `analysis.py` | usuwanie dryfu, wykrywanie skoków, odpowiedź na turę |
| Statystyka | `stats.py` | testy permutacyjne, delta Cliffa, bootstrap, poprawka BH |
| Test pamięci | `drift.py` | porównanie dnia pierwszego z ostatnim |
| Instrumenty | `instruments.py`, `transcribe.py`, `phrase.py` | gitara z mikrofonu, pianino po MIDI, nuty → impulsy, tonacja i tempo |
| Granie na żywo | `live.py` | odpowiedź w trakcie tur: głośnik, MIDI i nagranie |
| Panel na żywo | `panel.py`, `web/` | wykresy, świecąca grzybnia i granie w przeglądarce, także w telefonie |
| Tryb koncertowy | `concert.py`, `web/mycelium.js`, `web/concert.js` | pełny ekran dla publiczności: grzybnia wyrosła z fraz wszystkich sesji |
| Album | `album.py` | dawne sesje: lista, odsłuch i MP3 |
| Aplikacja | `app.py` | ten sam panel we własnym oknie, bez przeglądarki i terminala |
| Strażnik | `guard.py`, `notify.py` | wykrywa awarie w trakcie zapisu i powiadamia telefon |
| Grzybowe ucho | `ear.py` | zgaduje rytm z samej odpowiedzi, żywa grzybnia kontra kontrole |
| Orkiestra | `orchestra.py` | instrument i głośność każdego pudełka |
| Co polubiła | `preferences.py` | na które frazy próbka reaguje najmocniej, dzień po dniu, obok kontroli |
| Sonifikacja | `sonify.py` | sygnał → MIDI i WAV, bez zewnętrznego syntezatora |
| AI | `ai/` | regresja bayesowska na cechach rytmu, Thompson albo UCB |
| Przebieg | `experiment.py` | pętla tur, bezpieczeństwo, nauka w locie |
| Raport | `report.py` | cztery kryteria sukcesu policzone na danych |
| Linia poleceń | `cli.py` | `myco` |

## Szybki start

```bash
git clone https://github.com/DomDom2005/mycelial-orchestra
cd mycelial-orchestra
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

Bez sprzętu:

```bash
myco demo --out out/demo --turns 24 --days 2    # pełny przebieg, ok. 25 s
cat out/demo/raport.md                          # raport z kryteriami
```

Ze sprzętem (po wgraniu firmware, patrz [docs/hardware.md](docs/hardware.md)):

```bash
myco doctor --port COM3                              # czy układ odpowiada
myco notify                                          # raz: powiadomienia na telefon
myco listen --port COM3 --hours 48 --out data/nasluch   # etap 2: sam nasłuch
myco panel --port COM3 --out data/live               # granie w przeglądarce
myco run --port COM3 --turns 36 --days 3 --out data/sesja   # etapy 4-6
myco report data/sesja --print
myco sonify data/sesja --out out/koncert
```

W systemie Windows port wygląda jak `COM3`, w Linuksie jak `/dev/ttyUSB0`. Przy
pracy przez Wi-Fi zamiast `--port` podaj `--host 192.168.1.42`.

## Polecenia

| Polecenie | Do czego |
|-----------|----------|
| `myco selftest` | sprawdza cały łańcuch bez sprzętu (CI uruchamia to samo) |
| `myco demo` | cały eksperyment na symulatorze: dane, raport, MIDI, WAV |
| `myco doctor` | czy układ odpowiada, jaki ma szum i rozdzielczość |
| `myco listen` | etap 2: zapis bez bodźców przez zadaną liczbę godzin |
| `myco app` | granie na żywo we własnym oknie: pianino, gitara albo nagranie |
| `myco panel` | granie na żywo w przeglądarce: pianino, gitara albo nagranie |
| `myco play` | granie na żywo w terminalu, z mikrofonem, pianinem MIDI albo klawiszem |
| `myco phrase` | co program słyszy w nagraniu; zapisuje frazy dla AI |
| `myco run` | etapy 4–6: tury z rytmem, AI na przemian z losowaniem |
| `myco ear` | grzybowe ucho: czy z odpowiedzi da się odgadnąć rytm |
| `myco notify` | ustawia powiadomienia strażnika na telefonie |
| `myco analyze` | analiza zapisanej sesji, porównanie grup, test pamięci |
| `myco report` | raport z czterema kryteriami sukcesu |
| `myco sonify` | MIDI i WAV z sesji |
| `myco plan` | podgląd kolejnych tur bez pomiaru |
| `myco power` | ile tur potrzeba, żeby wykryć efekt danej wielkości |
| `myco sessions` | lista sesji w katalogu |

`--json` podaje się przed poleceniem (`myco --json report …`), a wynik nadaje się
wtedy do dalszego przetwarzania. Polecenia, które mierzą, przyjmują
`--config plik.toml` i `--simulate`. Przydatne przy próbach: `--turn-scale 0.05`
skraca wszystkie fazy tury dwudziestokrotnie, zachowując proporcje.

Bez `--out` zapis trafia do `data/<polecenie>-<data>`. Katalog, w którym jest już
sesja, nigdy nie zostanie nadpisany; `--resume` dopisuje do niej dalszy ciąg.

## Panel na żywo

```bash
myco panel --simulate            # bez sprzętu, czas płynie 60 razy szybciej
myco panel --host 192.168.1.42   # z prawdziwą grzybnią
```

W przeglądarce otwiera się strona z wykresem napięcia każdego pudełka i
rysunkiem grzybni. Pudełko świeci tak mocno, jak odchyla się jego napięcie, a gdy
zaczyna się skok, po strzępkach biegnie błysk. Próg w miliwoltach jest taki sam
dla wszystkich pudełek, więc zabita grzybnia nie rozbłyska tylko dlatego, że jest
cichsza.

Zagraj frazę na gitarze albo pianinie (patrz
[Granie na instrumencie](#granie-na-instrumencie)), sprawdź, co usłyszał program,
i wyślij. Zabrzmi w najbliższej turze, a kilka osób może ustawić się w kolejce.
Gdy nikt nie gra, wybiera program, chyba że to odznaczysz. Bez instrumentu rytm
można wystukać pod „Wystukaj sam rytm". „Włącz dźwięk" uruchamia dźwięk w
przeglądarce, więc słychać go też w telefonie.

**Na telefonie:** kliknij „Otwórz na telefonie" i zeskanuj kod QR. Telefon musi
być w tej samej sieci Wi-Fi. Jeśli Windows zapyta o zaporę, zezwól na sieci
prywatne. W adresie jest losowy klucz, nowy przy każdym uruchomieniu, bo kto go
ma, ten może puszczać impulsy do grzybni. `--local` zostawia panel tylko na tym
komputerze.

`myco run`, `myco listen` i `myco ear` pokazują tę samą stronę po dodaniu
`--panel`. Wtedy tylko wyświetla, bo o rytmach decyduje program.

<img src="docs/images/panel-phone.jpg" alt="Panel na telefonie" width="300">

### Album dawnych sesji

Kliknij „Album”, żeby zobaczyć wszystkie sesje z katalogu `data/`, od najnowszej.
„Posłuchaj” odtwarza sesję, „Zapisz MP3” zapisuje ją do pliku. Album tylko czyta:
niczego nie zmienia i nie dopisuje w katalogu sesji. Pokazuje też sesje przerwane
(słychać to, co zdążyło się nagrać) i mówi, które są uszkodzone. Sesja, która
właśnie trwa, będzie dostępna, gdy się skończy; w oknie programu posłuchasz jej od
razu, bez ponownego uruchamiania.

Słychać to, co grał panel: każde pudełko na swoim instrumencie, z głośnością zapisaną
w tej sesji. Starsze sesje nie mają zapisanej orkiestry, więc gra w nich sama żywa
grzybnia na domyślnych instrumentach. Czas płynie 30 razy szybciej. W czasie impulsów
i przez minutę po nich słychać sam rytm, bo napięcie jest wtedy śladem elektroniki.
Przerwy w zapisie są wycięte. Sesja, która trwałaby ponad 10 minut, gra odpowiednio
szybciej, więc dwie doby nasłuchu też mieszczą się w 10 minutach. Przygotowanie tak
długiego nagrania zajmuje około dziesięciu sekund.

### Orkiestra

Każde pudełko gra na własnym instrumencie, w jego rejestrze i w jednej wspólnej
tonacji: żywe próbki to bas, smyczki, dzwonki i flet, a dalej harfa, organy,
marimba i klarnet. W części „Orkiestra" wybierasz pudełku inny instrument i
ustawiasz głośność, a ▶ gra krótką próbkę. Kropka przy nazwie zapala się, gdy to
pudełko słychać. To zmienia tylko dźwięk, nigdy pomiar ani AI.

Pudełka kontrolne są na początku wyciszone, więc domyślnie słychać samą żywą
grzybnię. Podgłośnij je, żeby porównać. **Nie oceniaj na ucho, kto żyje:**
wysokość i głośność nut zależą od wahań w samym pudełku, więc cichy szum
elektryczny z kontroli też zamienia się w nuty.

Ustawienia są wspólne dla wszystkich otwartych stron i zostają na następną sesję
(w pliku `.mycelial-orchestra/orkiestra.json` w katalogu domowym). Katalog sesji ma
swój `orkiestra.json`, więc `myco sonify` zagra nagranie z ostatnimi ustawieniami
tej sesji. Sesja, której nikt nie słuchał, nie ma tego pliku i wtedy wszystkie
pudełka grają tak samo głośno. `--channels killed1` pozwala usłyszeć pudełko, nawet
jeśli było wyciszone.

### Film z koncertu

„Zrób film” w części „Film z koncertu” robi pionowy plik MP4 (H.264 i AAC, czyli
formaty, które odtwarza każdy telefon) ze świecącą grzybnią i jej muzyką. Guzik
działa, gdy grzybnia odpowie na pierwszy rytm. Film trwa do około 75 sekund: program
wybiera najmocniejsze odpowiedzi, a najpierw tury zagrane przez człowieka. Gotowy film
obejrzysz od razu w panelu. „Zapisz film” zapisuje kopię, także na telefonie z otwartym
panelem, a „Pokaż plik w folderze” otwiera katalog sesji.

<img src="docs/images/film.jpg" alt="Klatka z filmu" width="240">

Obraz i dźwięk powstają z tej samej listy nut, więc pudełko rozbłyska w chwili, gdy
zaczyna się jego nuta. Gra orkiestra ustawiona w tej sesji. Film z symulatora ma pod
tytułem napis „symulowana grzybnia”. Odpowiedź jest przyspieszona 30 razy i to też
jest napisane na dole obrazu.

`myco film data/nazwa-sesji` robi film z dowolnej wcześniejszej sesji.

### Tryb koncertowy

„Tryb koncertowy” wypełnia cały ekran telewizora albo projektora jedną cyfrową
grzybnią. Z każdej zagranej przez Ciebie frazy wyrasta nowa gałąź, a z każdego
uderzenia boczna strzępka, tym dłuższa, im głośniej grasz. Po otwarciu grzybnia
odrasta ze wszystkich sesji w `data/`, od najstarszej, z datami na ekranie.

<img src="docs/images/concert.jpg" alt="Tryb koncertowy: grzybnia wyrosła z fraz kilku sesji" width="720">

**Kształt to pamięć Twojego grania, a nie pomiar.** Na żywo jest tylko światło:
poświata i fale biorą się z napięcia żywych pudełek, a gałąź błyska przy każdej ich
nucie, którą słychać. Z rytmów wybranych przez program nic nie wyrasta. Fraza zostaje
na stałe, gdy jej tura dobiegnie końca. Sesje są tylko czytane, nigdy zmieniane, a
uszkodzone są pomijane.

- **Dwa ekrany** (w Windows tryb „Rozszerz”): w `myco app` koncert otwiera się w osobnym
  oknie na drugim ekranie, a panel zostaje przy Tobie. „Zakończ koncert” w panelu go
  zamyka.
- **Jeden ekran albo obraz powielony:** koncert zasłania panel. Rusz myszą, żeby zobaczyć
  przyciski: gitara, pianino, dźwięk. Spacja wystukuje rytm, Enter go wysyła, Esc
  kończy. Grać można też z telefonu.
- **W przeglądarce** (`myco panel`): najpierw przeciągnij jej okno na telewizor, potem
  kliknij.

### Jako aplikacja

```bash
pip install -e ".[app]"          # raz
myco app --simulate              # otwiera własne okno zamiast karty przeglądarki
myco app --simulate --shortcut   # Windows: robi skrót na pulpicie
```

W oknie jest ten sam panel, a opcje są takie jak w `myco panel`. Pianino i
mikrofon działają bez pytania o zgodę, bo okno pokazuje tylko stronę programu.
Zamknięcie okna kończy sesję i program. Niedokończona tura przepada, a wszystko,
co nagrano wcześniej, jest zapisane. Przy prawdziwej grzybni okno pyta przed
zamknięciem. Widok na telefonie działa tak samo.

Skrót uruchamia aplikację bez terminala i pamięta pozostałe opcje, na przykład
`myco app --host 192.168.1.42 --shortcut`. Gdy coś pójdzie nie tak, okienko poda
przyczynę, a szczegóły są w pliku `.mycelial-orchestra/app.log` w katalogu
domowym. W Windows okno korzysta z WebView2, które jest częścią Windows 11. W
Linuksie i macOS `pywebview` może wymagać [dodatkowych
pakietów](https://pywebview.flowrl.com/guide/installation.html).

### Podłączanie prawdziwej płytki

W `myco panel` i `myco app` przycisk „Podłącz grzybnię" otwiera kreator, który
przeprowadza z symulacji na żywą grzybnię, bez terminala:

1. **Płytka.** Sam znajduje ESP32 na USB albo w domowej sieci Wi-Fi i sprawdza, czy
   ma w sobie właściwy program. Jeśli nie, pokazuje gotowe polecenia.
2. **Połączenia.** Przez około 20 sekund słucha każdego wejścia i mówi, co jest nie
   tak i które przewody sprawdzić: źle ustawiony przełącznik ADDR, milczący moduł,
   luźny przewód, igła bez kontaktu. Najpierw na opornikach, potem na igłach.
3. **Grzybnia.** Kończy i zapisuje symulację, a potem w tym samym oknie zaczyna nową
   sesję. „Słuchaj grzybni" zapisuje bez żadnych bodźców i jest właściwym wyborem
   dla pierwszego układu. Granie wymaga toru impulsów i osobnego potwierdzenia.

Kreator używa `configs/koszyk1.toml`; zmienia to `--config`. W czasie sprawdzania
nigdy nie wysyła impulsu i nie zmienia żadnego limitu bezpieczeństwa. Gdy igły są na
kablu USB, nie ruszy, dopóki laptop się ładuje. Jeśli płytka zniknie w chwili
przełączania, program wraca do symulacji.

**Czego nie widzi.** Płytka mierzy napięcie, a nie styk. Opornik, który wypadł, może
wyglądać tak samo jak wpięty, a odłączona igła może wyglądać jak opornik, więc
kreator prosi, żeby te przewody obejrzeć samemu. Progi są szacunkiem. Kreator
sprawdzono z prawdziwym firmware na udawanej płytce (`tests/board`), ale nigdy z
fizycznym ESP32. Próba bez płytki, w Linuksie: `python tests/try_wizard.py`.

## Granie na instrumencie

```bash
myco panel --simulate            # albo: myco app --simulate
```

| Instrument | Jak go podłączyć |
|------------|------------------|
| **Pianino z USB (MIDI)** | podłącz kabel, kliknij „Podłącz pianino" i graj |
| **Gitara, pianino akustyczne** | kliknij „Nagraj gitarę" i graj do mikrofonu laptopa |
| **Nagranie z telefonu** | „Albo wgraj nagranie" przyjmuje m4a, mp3 i wav |

Fraza trwa do 30 sekund i kończy się po dwóch sekundach ciszy, więc podczas
grania nie trzeba dotykać komputera. Program pokazuje, co usłyszał: nuty,
tonację i impulsy, które wyśle. „Posłuchaj" odtwarza to na próbę, a „Zagraj to
grzybni" wysyła. MIDI działa w Chrome, Edge i innych przeglądarkach z
rodziny Chromium. Gdy przeglądarka je zablokuje, zezwól na nie ikoną przy pasku
adresu. Mikrofon i MIDI działają tylko na komputerze, na którym chodzi program, bo przeglądarki nie dają
ich stronom otwartym po zwykłym HTTP. Na telefonie nagraj się dyktafonem i wgraj
plik.

**Co trafia do grzybni.** Grzybnia nie ma uszu, więc muzyka zamienia się w
impulsy:

| W muzyce | W impulsach |
|----------|-------------|
| kiedy zaczyna się dźwięk | kiedy pada impuls |
| głośność | napięcie impulsu, od 4/9 do pełnej amplitudy |
| wysokość (w akordzie: najgłośniejszego dźwięku) | długość impulsu, od 1/3 (wysoki) do pełnej (niski) |

Fraza trafia na 32 pola i zostaje rozciągnięta do dwóch minut, czyli tyle samo,
ile bodziec trwał dotąd. Nie potrzebujesz metronomu: program sam znajduje siatkę,
która najlepiej pasuje do gry. Głośność i wysokość mogą impuls tylko osłabić,
nigdy przekroczyć napięcia i długości z konfiguracji.

**Odpowiedź.** Grzybnia reaguje w minutach, więc gracie na zmianę. Po fazie
słuchania słychać Twoją frazę, a po niej odpowiedź przyspieszoną 30 razy, w tej
samej tonacji i tempie, każde pudełko w rejestrze swojego instrumentu. Tonację i
skalę wybiera program na podstawie Twojej gry. Od napięcia grzybni zależy, który dźwięk skali zabrzmi, kiedy i jak
głośno.

**Twój repertuar.** Każda wysłana fraza zapisuje się w katalogu `frazy/` sesji i
pojawia się pod „Twoje frazy"; kliknięcie gra ją jeszcze raz. Powtórki są ważne:
jedna tura niewiele mówi, a dziesięć tur tego samego riffu da się uśrednić. Od
trzech fraz AI wybiera tylko spośród nich. Pełny eksperyment na Twojej muzyce, z
losowaniem do porównania i zabitą grzybnią jako kontrolą:

```bash
myco phrase riff1.wav piosenka.mid --save frazy --listen odsluch   # sprawdź, co słyszy
myco run --port COM3 --phrases frazy --turns 36 --days 3 --out data/moja-muzyka
```

Na symulatorze, przy dziesięciu wymyślonych frazach i 150 turach, wybory AI były
w drugiej połowie lepsze od losowych o 0,41 odchylenia standardowego (60
przebiegów, błąd standardowy 0,04; co dwudziesty przebieg wyszedł ujemny). To
mniej niż przy gotowych rytmach. Im bardziej różne frazy, tym większy wybór ma AI.

**W terminalu:**

```bash
pip install -e ".[live,midi]"                     # mikrofon, głośnik, MIDI
myco play --host 192.168.1.42 --input midi --sound speaker
```

`--input mic` słucha mikrofonu, a `--input keys` pozwala stukać w klawisz.
Zamiast grać można wpisać wzór (`x..x..x.`), nazwę frazy, `ai`, `cisza` albo
`koniec`. Zapis trwa w czasie grania i namysłu, więc cisza tylko się wydłuża.
Przy mikrofonie załóż słuchawki, bo inaczej usłyszy on także grzyba.

Między frazami słychać pojedyncze dźwięki z bieżącego poziomu napięcia. W czasie
impulsów i minutę po nich instrument milczy, bo wtedy grałaby elektronika.
`--record plik.wav` zapisuje to, co słychać. `--sound` i `--record` działają też
w `myco run` i `myco listen`.

Tury człowieka mają w danych osobną etykietę (`human`) i nie wchodzą do
porównania AI z losowaniem.

**Jak dobrze słyszy.** Na próbnych frazach zagranych brzmieniami z próbek
pianina i gitary program prawie zawsze znajdował początki dźwięków (98–100%), a
nuty melodii w 97–99% przypadków. Gitara elektryczna często dostawała dodatkowe
nuty oktawę wyżej. W akordach program znajduje około jednej trzeciej dźwięków,
zwykle dość, żeby podać tonację. Nie był jeszcze sprawdzony na prawdziwym
instrumencie w prawdziwym pokoju. Nuty z pianina MIDI przychodzą dokładnie tak,
jak zostały zagrane.

## Strażnik eksperymentu

Zapis trwa całymi dniami, więc program go pilnuje. Co minutę sprawdza każde
pudełko i otoczenie:

| Problem | Po czym poznaje |
|---------|-----------------|
| odpadła elektroda | szum dużo większy niż zwykle w tym pudełku albo wejście poza zakresem |
| ktoś poruszył igłę | poziom napięcia przeskakuje w dwie sekundy i już nie wraca |
| podłoże może wysychać | wilgotność o 12 punktów niższa niż w pierwszej godzinie |
| za ciepło | ostrzeżenie przy 26°C; powyżej 28°C rytmy czekają, aż ostygnie |
| brak łączności | układ przestaje nadawać |
| brak danych, wynik stoi w miejscu, pełny dysk | wprost |

O problemie słyszysz raz, potem gdy minie, a jeśli trwa, to co 6 godzin. Co 12
godzin przychodzi krótkie „Wszystko gra". Progi są w sekcji `[guard]`
konfiguracji. To szacunki, które trzeba poprawić po pierwszych dniach z prawdziwą
grzybnią.

**Powiadomienia na telefon** idą przez darmową aplikację [ntfy](https://ntfy.sh),
bez zakładania konta. Uruchom raz `myco notify` i wpisz w aplikacji temat, który
się pokaże. Od tej pory ostrzeżenia wysyła każdy pomiar ze sprzętem; na
symulatorze dodaj `--notify`. Temat działa jak hasło: kto go zna, może czytać
wiadomości, które przechodzą przez serwer ntfy.sh. Leży w twoim katalogu domowym,
a nie w repozytorium. `myco notify --off` wyłącza powiadomienia.

**Po przerwie.** Gdy urwie się łączność, program próbuje do skutku. Dziura zostaje
w zapisie jako brak danych, a przerwana tura gra od początku z tym samym rytmem.
Jeśli zatrzymał się sam program albo komputer, uruchom to samo polecenie z
`--resume` i tym samym `--out`. Zapis idzie dalej, a AI wraca dokładnie tam, gdzie
była. Dopóki elektroda jest odłączona, jej pudełko nie liczy się do nagrody, więc
AI nie uczy się szumu.

Awarie da się przećwiczyć na symulatorze:

```bash
myco listen --simulate --hours 6 --fault electrode:live2@1 --fault disconnect@3+0.5
```

**Czego strażnik nie widzi.** W podłożu nie ma czujnika wilgoci: o wysychaniu
wnioskujemy z wilgotności powietrza przy czujniku. A gdy zasilanie straci sam
laptop, nie ma kto wysłać ostrzeżenia. Znakiem jest wtedy brak wiadomości
„Wszystko gra".

## Grzybowe ucho

```bash
myco ear --simulate --rounds 36              # próba na symulatorze
myco ear --port COM3 --out data/ucho --panel   # 48 h z prawdziwą grzybnią
myco ear --session data/ucho                 # ponowne policzenie wyniku
```

Program gra cztery rytmy w losowej kolejności. Potem model patrzy **tylko na
odpowiedź** i zgaduje, który z nich zagrał. Zgadywanie na ślepo daje 25%. Jeśli
żywa grzybnia zdradza rytm częściej niż zabita i samo podłoże, to w jej sygnale
został ślad *układu* uderzeń. To mocniejszy dowód niż „po bodźcu sygnał wzrósł".

![Grzybowe ucho w trakcie pomiaru](docs/images/ear.jpg)

Trzy rzeczy pilnują, żeby wynik był uczciwy:

- **Równa dawka.** Każdy rytm ma cztery uderzenia, więc nie wystarczy policzyć
  impulsów. Program odrzuci zestaw z nierównymi rytmami.
- **Rundy.** W każdej rundzie jest każdy rytm dokładnie raz, więc starzenie się
  próbki nie zdradza odpowiedzi. Runda z dziurą albo z odpadniętą elektrodą
  wypada w całości.
- **Bez podglądania.** Model nigdy nie zgaduje tury z rundy, na której się uczył.
  Wartość p pochodzi z tasowania etykiet wewnątrz rund, czyli dokładnie tak, jak
  losowana była kolejność.

Werdykt jest pozytywny tylko wtedy, gdy z żywej grzybni model trafia częściej niż
przypadkiem **i** lepiej niż z każdej grupy kontrolnej osobno. Jeśli wszystkie
pudełka zdradzają rytm tak samo, raport mówi, że ucho może słyszeć elektronikę.

**Ile to trwa.** Na symulatorze 36 rund (48 godzin) dało werdykt pozytywny w 45 z
60 przebiegów, a z żywej grzybni model trafiał w 43% tur. Gdy grzybnia nie
reagowała, żaden z 60 przebiegów nie dał fałszywego sukcesu. Prawdziwy efekt może
być słabszy albo żaden, więc wynik negatywny po 48 godzinach nie dowodzi, że
grzybnia nie słyszy.

W trakcie pomiaru panel pokazuje bieżący wynik. Uczy się on tylko na wcześniejszych
rundach i jest do oglądania; wniosek daje raport `ucho.md`.

## Co polubiła grzybnia

Kliknij w panelu „Co polubiła grzybnia”. Ekran pokazuje, na które frazy ta
próbka reaguje najmocniej, jak na tych samych frazach wypadły kontrole i jak to
się zmienia z dnia na dzień. Liczy się z zapisanych tur, więc działa też w
trakcie pomiaru.

![Co polubiła grzybnia: ranking fraz obok kontroli](docs/images/likes.jpg)

Ulubioną frazę nazywa dopiero, gdy zgadza się wszystko naraz:

- fraza zagrała co najmniej 3 razy i były co najmniej 3 tury z ciszą,
- żywa grzybnia reaguje mocniej niż zabita **i** mocniej niż samo podłoże,
  każde porównane osobno,
- fraza odstaje od pozostałych w teście permutacyjnym z poprawką Holma,
  tasowanym w obrębie dnia,
- kontrole nie rozróżniają fraz. Jeśli rozróżniają, to może być elektronika, i
  ekran to mówi.

W innym razie pisze, czego brakuje. **Każde pudełko może lubić co innego.**
Średnia z pudełek nie pokaże wtedy ulubionej, więc można wybrać jedno pudełko.

**Dni.** Do oceny zmiany potrzeba co najmniej 6 tur tej samej frazy w różne dni.
Dla całej próbki jednostką jest blok około 4 godzin, bo sąsiednie tury są do
siebie podobne. Ekran nie zna przyczyny zmiany: może to być przyzwyczajenie,
wysychanie albo poruszone elektrody.

**Które nagrania.** Sesje z prawdziwą grzybnią z tego samego katalogu i z tymi
samymi ustawieniami są łączone, przy założeniu, że w pudełkach są wciąż te same
próbki; można też wybrać tylko trwającą sesję. Sesje z symulatora są wyraźnie
oznaczone i nigdy się nie łączą: ani z prawdziwymi, ani ze sobą. Żeby zobaczyć
kilka dni naraz:

```bash
myco run --simulate --days 5 --turns 72 --out data/piec-dni   # najwyżej kilka minut
myco panel --simulate     # potem wybierz tę sesję w polu „Dane”
```

Na sztucznych danych, w których każda fraza działała tak samo, ekran wskazał
błędnie najlepszą albo najsłabszą w około 3 do 7% z 200 prób. W pięciodniowej
sesji z symulatora ranking pojedynczego pudełka zgadzał się z jego ukrytym
gustem (korelacja rang od 0,68 do 0,89 w czterech pudełkach). Na prawdziwej
grzybni nie był sprawdzany.

## Jak wygląda jedna tura

```
│ cisza 5 min │ rytm 2 min │ słuchanie 10 min │ przerwa 3 min │
  ↑ odniesienie  ↑ wycinane   ↑ stąd odpowiedź   ↑ zapis trwa
                   z analizy     (bez 1. minuty)
```

Faza bodźca w całości wypada z analizy, a z fazy słuchania odcinamy jeszcze
pierwszą minutę (`analysis.guard_s`). Powód jest konkretny: impulsy zostawiają
artefakt elektryczny widoczny **także w pudełkach kontrolnych**. Bez tego
odcięcia porównanie grup mierzyłoby elektronikę, a nie grzybnię — widać to było
na symulatorze, gdzie zabita grzybnia „odpowiadała" mocniej niż żywa.

Rytm to osiem pól po 5 sekund, powtórzone trzy razy, czyli równo 120 sekund,
tyle co faza bodźca. Uderzenie jest dwufazowym impulsem ±0,5 V. Fraza z
instrumentu ma 32 pola po 3,75 sekundy, grane raz, czyli też 120 sekund.

## Jak liczymy odpowiedź

1. Uzupełniamy krótkie braki danych, dłuższe zostawiamy jako brak.
2. Usuwamy dryf medianą ruchomą w oknie 10 minut. Okno musi być wyraźnie
   dłuższe niż pojedynczy skok (dziesiątki sekund do kilku minut), bo inaczej
   filtr zjada właśnie to, co chcemy zmierzyć — pilnuje tego test
   `test_za_krotkie_okno_zjada_odpowiedz`.
3. Liczymy metrykę w oknie przed bodźcem i po nim. Domyślna metryka
   `activity` to średnia bezwzględna zmiana napięcia w mV na minutę; są też
   `spike_rate`, `spike_amplitude` i `range`.
4. Odpowiedź tury = (po) − (przed), wyrażona w odchyleniach standardowych z tur
   **z ciszą** dla tego samego kanału. Tury z ciszą są wplatane co piątą turę
   właśnie po to, żeby mieć to odniesienie. Kilka pierwszych cisz może przypadkiem
   wypaść prawie tak samo i wtedy zwykła odpowiedź wyglądałaby na ogromną, więc na
   początku liczy się też rozrzut wszystkich tur. Jego waga maleje z każdą ciszą.
5. Grupy porównujemy testem permutacyjnym z poprawką Benjaminiego-Hochberga,
   podając deltę Cliffa i przedział ufności bootstrap.

Skoki wykrywamy progiem liczonym z MAD (odchylenie bezwzględne od mediany), a
nie z odchylenia standardowego — inaczej same skoki podniosłyby próg.

## Jak działa AI

Model: **regresja liniowa bayesowska** na cechach rytmu, z czynnikiem
zapominania. Rytmy wybiera **próbkowanie Thompsona** albo **UCB**. Nie ma tu
sieci neuronowej i nie potrzeba karty graficznej, bo problemem nie jest rozmiar
danych, tylko ich brak: jedna tura to 20 minut, czyli najwyżej 72 próby na dobę,
a odpowiedź grzybni zmienia się z dnia na dzień.

Cechy rytmu: gęstość, najdłuższa przerwa, średnia przerwa, regularność przerw,
synkopa, „skupienie" uderzeń i przewaga pierwszej połowy. Do tego dwie cechy
kontekstowe:

- **świeżość** — czy ten rytm był grany przed chwilą,
- **zmęczenie** — jak często grano go ostatnio.

Bez tych dwóch cech agent gra najlepszy rytm w kółko, a grzybnia się
przyzwyczaja. Na symulatorze (60 przebiegów po 150 tur) przewaga nad losowaniem
spada wtedy z +0,52 do zera.

Nagrody skalujemy medianą i MAD, a potem przycinamy do ±4. Rozkład odpowiedzi
ma ciężki ogon, więc bez tego kroku model uczyłby się głównie na wartościach
odstających.

**Ile to daje.** W drugiej połowie sesji rytmy AI wywołują na symulatorze
odpowiedź silniejszą od losowych średnio o 0,52 odchylenia (60 przebiegów, błąd
standardowy 0,04). Pojedynczy przebieg wychodzi na minus mniej więcej raz na
dwadzieścia, więc jedna sesja niczego nie przesądza. To wynik symulatora, nie grzybni.

Agent domyślnie maksymalizuje średnią po pudełkach z żywą grzybnią. Możesz go
uczyć na jednym pudełku: `reward_channel = "live1"` w sekcji `[ai]` albo
`myco run --reward-channel live1`. Raport oceni wtedy kryterium 3 na tym samym
pudełku. Przewaga jest podobna (+0,65, błąd standardowy 0,08), ale wyniki mocniej
skaczą: co piąty przebieg wychodzi na minus.

Porównanie z losowaniem jest przeplatane co drugą turę, a nie rozdzielone na
osobne dni — inaczej różnicę tłumaczyłaby pora dnia albo wiek próbki. Agent
uczy się także z tur losowych, bo to te same pomiary tej samej grzybni;
porównanie dotyczy tego, **kto wybiera** rytm.

## Co pokazuje raport

`myco report` liczy cztery kryteria sukcesu z planu projektu:

| # | Kryterium | Kiedy TAK |
|---|-----------|-----------|
| 1 | Gra | zapis ciągły, braki danych poniżej 5% |
| 2 | Reaguje | żywa grzybnia odpowiada mocniej niż **każda** kontrola, po poprawce na wielokrotne testowanie |
| 3 | Uczy się | rytmy AI dają silniejszą odpowiedź niż losowe (plus rozbicie na pierwszą i drugą połowę sesji) |
| 4 | Zmienia się | po kilku dniach odpowiedź na te same rytmy zmienia się bardziej niż w kontrolach |

Raport podaje też korelację odpowiedzi z temperaturą i wilgotnością. Wartości
blisko zera znaczą, że „gra" grzyb, a nie pogoda.

**Uczciwa uwaga o liczbie prób.** Przy 4 pudełkach żywych i 2 kontrolnych test
permutacyjny na poziomie pudełek ma najmniejsze możliwe p równe 1/15, czyli
około 0,067 — nie da się osiągnąć p < 0,05, nawet przy idealnej różnicy.
Dlatego kryterium 4 liczy dwa testy: na poziomie pudełek (uczciwy, ale słaby) i
na parach (pudełko, rytm) (więcej prób, ale pary z tego samego pudełka nie są
niezależne). Raport pokazuje oba i mówi, który zadecydował. Jeśli ten wynik ma
być mocny, potrzeba więcej pudełek — `myco power` podpowie ile tur.

## Sprzęt i firmware

Schemat połączeń, mapa kanałów, piny i próba na sucho: [docs/hardware.md](docs/hardware.md).

Firmware (PlatformIO, `firmware/esp32/`) nie używa zewnętrznych bibliotek —
sterownik ADS1115 i SHT31 jest napisany na samym `Wire`, żeby kompilacja nie
zależała od cudzych wersji.

```bash
cd firmware/esp32
pio run -t upload          # wgranie przez USB
pio device monitor -b 230400
```

Logikę protokołu da się sprawdzić bez układu:

```bash
g++ -std=c++17 -I src test_native/test_protocol.cpp src/protocol.cpp -o mo_test && ./mo_test
```

Test `tests/test_firmware_protocol.py` kompiluje ten sam kod i sprawdza, czy
firmware przyjmuje dokładnie te polecenia, które generuje strona pythonowa, i
czy odrzuca te, które łamią limity bezpieczeństwa. Jeśli zmienisz protokół po
jednej stronie, ten test nie przejdzie.

## Bezpieczeństwo elektryczne

Do grzybni idzie prąd, więc te zasady nie są formalnością.

1. **Nic z gniazdka.** ESP32 zasilany z powerbanku, laptop na baterii. Zasilacz
   impulsowy w torze pomiarowym to zakłócenia 50 Hz i potencjalny prąd upływu
   przez próbkę. **Pianino na kablu USB też się liczy:** jeśli działa z zasilacza,
   łączy laptopa z gniazdkiem. Wtedy podłącz ESP32 przez Wi-Fi (`--host`) i zasil
   go z powerbanku albo zasil pianino bateriami.
2. **Opornik 10 kΩ w każdej linii bodźca.** Przy 0,5 V ogranicza prąd do 50 µA
   nawet przy zwarciu elektrod. Program nie przyjmie konfiguracji z opornikiem
   poniżej 1 kΩ.
3. **Limit amplitudy 1,5 V, pilnowany w trzech miejscach:** w konfiguracji
   (`max_amplitude_v`), w sterowniku ESP32 po stronie komputera
   (`ABSOLUTE_MAX_AMPLITUDE_V`) i w samym firmware (`kMaxAmplitudeMv`). Układ
   odrzuci zbyt duże napięcie, nawet jeśli komputer je wyśle. Zaczynaj od
   ±0,5 V i zwiększaj dopiero wtedy, gdy etap 4 nic nie pokaże.
4. **Impuls dwufazowy i symetryczny**, z powrotem do wspólnego potencjału po
   każdym uderzeniu. Ogranicza to elektrolizę i osadzanie metalu na igłach.
   Firmware nie pozwoli na impuls dłuższy niż 200 ms ani na więcej niż 10%
   czasu z włączonym napięciem.
5. **Nie dotykaj elektrod przy pracującym układzie.** Człowiek gra na
   instrumencie albo klawiaturze, a nie na elektrodach.
6. **Przerwanie jest natychmiastowe.** Ctrl+C kończy bieżącą turę i wysyła do
   układu polecenie `Z`, które gasi wyjścia i rozłącza multiplekser. Zamknięcie
   programu też to robi.
7. **Limit temperatury.** Program wstrzymuje bodźce, gdy podłoże przekroczy
   28°C, bo powyżej 30°C grzybnia ulega uszkodzeniu. Zapis trwa, a rytmy wracają,
   gdy ostygnie o stopień. Firmware dodatkowo ostrzega
   w logu.
8. **Grzybów z pudełek z elektrodami się nie je.**

## Bezpieczeństwo biologiczne

- Zarodniki grzybów uprawnych mogą wywołać alergiczne zapalenie płuc. Wietrz
  pomieszczenie, usuwaj owocniki, zanim kapelusze się spłaszczą, i nie trzymaj
  próbek w sypialni. Przy astmie albo uporczywym kaszlu przerwij pracę i
  skonsultuj się z lekarzem.
- Pracuj w rękawiczkach i maseczce FFP2 przy otwieraniu pudełek.
- Spleśniałe (zielone) próbki wyrzucaj zamknięte, nie otwieraj ich w mieszkaniu.
- Szybkowar otwieraj dopiero po ostygnięciu i spadku ciśnienia.

## Założenia i czego ten kod nie wie

Program powstał, zanim kupiony został jakikolwiek sprzęt, więc przyjmuje
założenia. Są wypisane tutaj, żeby dało się je poprawić, gdy pojawią się
prawdziwe dane.

**Sprzęt**

- ESP32 z układem ESP-WROOM-32 (wersje S3 i C3 nie mają wyjść analogowych),
  cztery moduły ADS1115 pod adresami 0x48–0x4B, multiplekser CD74HC4067,
  czujnik SHT31, elektrody z igieł ze stali nierdzewnej.
- Osiem pudełek: 4 żywa grzybnia, 2 zabita, 2 samo podłoże. Mapa kanałów jest w
  `configs/default.toml`, nie w kodzie. Mniejszy pierwszy układ z jednym modułem
  ADS1115 opisuje `configs/koszyk1.toml`.
- Próbkowanie 1 Hz, zakres ±0,256 V (jeden bit to 7,8 µV), 8 pomiarów
  uśrednianych na kanał.

**Sygnał grzybni** (te liczby są najbardziej niepewne)

- Skoki napięcia rzędu pojedynczych miliwoltów, trwające dziesiątki sekund do
  kilku minut, rzadkie (rząd kilku na godzinę).
- Powolny dryf linii bazowej w skali godzin.
- Odpowiedź na bodziec pojawia się z opóźnieniem i zanika w ciągu kilku minut.
- Przyzwyczajenie do powtarzanego rytmu i powolna zmiana „upodobań" z dnia na
  dzień.

Te założenia są zapisane wprost w symulatorze (`devices/simulator.py`) i tylko
tam. Symulator **nie udaje biologii** — odtwarza te cechy sygnału, które musi
umieć obsłużyć oprogramowanie. Jeżeli prawdziwa grzybnia okaże się inna,
poprawiasz jeden plik, a testy pokażą, co przestało działać.

**Czego ten kod nie wie**

- Jak zachowa się prawdziwy układ. Firmware się kompiluje, a protokół ma testy
  na udawanym układzie, ale nic nie działało jeszcze na fizycznym ESP32. Głośnik,
  mikrofon, pianino MIDI i panel na fizycznym telefonie też nie były sprawdzone; panel i okno
  aplikacji były sprawdzane na symulatorze.
- Czy grzybnia w ogóle odpowie na ±0,5 V. Dlatego symulator ma przełącznik
  `--response-strength 0`: scenariusz „etap 4 się nie udał" musi przechodzić
  przez cały program tak samo, bez wywrotki.
- Czy mocniejszy bodziec okaże się potrzebny, i czy wygra impuls elektryczny,
  czy stukanie (`mode = "tap"`). Oba tryby są zaimplementowane.
- Czy głośność i wysokość zamienione na napięcie i długość impulsu cokolwiek dla
  grzybni znaczą. Symulator reaguje na głośność, a wysokość pomija; jedno i
  drugie to założenie. AI patrzy tylko na rytm frazy.
- Które cechy rytmu są dla grzybni istotne. Lista cech jest zgadywana; jeśli
  prawdziwa grzybnia reaguje na coś innego, dopisz cechę w `rhythms.py`.
- Jaka skala i brzmienie będą brzmieć dobrze. `--scale` ma sześć skal do wyboru.

**Czego nie ma w kodzie, bo zależy od osoby**

- Nazwa sieci Wi-Fi i hasło (podawane przez zmienne środowiskowe przy budowaniu
  firmware, nie trzymane w repozytorium).
- Styl muzyczny i dobór brzmienia na koncert.
- Protokół ślepego testu na słuchaczach — program daje tylko kolejność nagrań
  (`sonify.blind_test_pairs`).

## Struktura repozytorium

```
configs/default.toml          konfiguracja: kanały, czasy tury, bodziec, AI
configs/koszyk1.toml          pierwszy, mniejszy układ: jedno pudełko i opornik
docs/hardware.md              schemat połączeń i próba na sucho
firmware/esp32/               firmware (PlatformIO) + test protokołu w C++
src/mycelial_orchestra/
    config.py                 konfiguracja i limity bezpieczeństwa
    rhythms.py                rytmy i ich cechy
    devices/                  symulator, ESP32, protokół, transport, ponowne łączenie
    recording.py              zapis i odczyt sesji
    analysis.py               sygnał, skoki, odpowiedzi, porównanie grup
    stats.py                  testy permutacyjne i miary efektu
    drift.py                  test pamięci, AI kontra losowanie
    ai/                       model, agenci, plan tur
    transcribe.py             nagranie gitary albo pianina → nuty
    phrase.py                 fraza: tonacja, tempo, impulsy dla grzybni
    instruments.py            mikrofon, pianino MIDI, repertuar
    live.py                   granie na żywo: pytanie w terminalu, głośnik, MIDI
    panel.py, web/            panel na żywo: serwer i strona
    concert.py                tryb koncertowy: frazy ze wszystkich sesji
    album.py                  dawne sesje: lista, odsłuch, MP3
    wizard.py                 kreator: znajdź płytkę, sprawdź elektrody, przejdź na żywo
    app.py                    panel we własnym oknie, skrót na pulpicie
    guard.py                  wykrywanie awarii w trakcie zapisu
    notify.py                 powiadomienia na telefon (ntfy)
    ear.py                    zgadywanie rytmu z odpowiedzi
    preferences.py            na które frazy próbka reaguje, dzień po dniu
    listeners.py              jak dźwięk, panel, strażnik i ucho podłączają się do pomiaru
    orchestra.py              instrumenty i głośności pudełek
    sonify.py                 MIDI i WAV
    experiment.py             pętla tur
    report.py                 raport z kryteriami sukcesu
    cli.py                    polecenie myco
tests/                        testy, wszystkie bez sprzętu
```

## Rozwój

```bash
pytest -q                     # wszystkie testy (ok. czterech minut)
pytest -q -m "not slow"       # bez testów symulujących setki tur
ruff check src tests && ruff format --check src tests
```

CI (GitHub Actions) uruchamia testy na Pythonie 3.11, 3.12 i 3.13, kompiluje
protokół firmware, buduje firmware dla ESP32 i przeprowadza cały eksperyment na
symulatorze, razem z grzybowym uchem i zerwaną łącznością, zapisując raporty jako
artefakt.

Licencja: MIT.
