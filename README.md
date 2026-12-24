# Mycelial Orchestra — jam session z grzybem

Oprogramowanie do eksperymentu, w którym człowiek gra rytm do grzybni boczniaka,
jej sygnał napięciowy zamienia się w muzykę, a AI uczy się reakcji tej
konkretnej próbki i dobiera kolejne rytmy. Obok żywej grzybni mierzymy zabitą
grzybnię i samo podłoże, żeby dało się odróżnić reakcję grzyba od reakcji
elektroniki.

**Wszystko działa bez sprzętu.** Symulator grzybni pozwala przejść cały
eksperyment, analizę, statystykę i muzykę na samym laptopie:

```bash
pip install -e ".[dev]"
myco selftest                 # sprawdza cały łańcuch, kilka sekund
myco demo --out out/demo      # 2 dni po 12 tur, raport + MIDI + WAV
```

## Spis treści

- [Co to robi](#co-to-robi)
- [Szybki start](#szybki-start)
- [Polecenia](#polecenia)
- [Granie na żywo](#granie-na-żywo)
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
| Granie na żywo | `live.py` | rytm z klawiatury, głośnik, MIDI i nagranie w trakcie tur |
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
myco listen --port COM3 --hours 48 --out data/nasluch   # etap 2: sam nasłuch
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
| `myco play` | jam session: ty podajesz rytm, grzybnia odpowiada na żywo |
| `myco run` | etapy 4–6: tury z rytmem, AI na przemian z losowaniem |
| `myco analyze` | analiza zapisanej sesji, porównanie grup, test pamięci |
| `myco report` | raport z czterema kryteriami sukcesu |
| `myco sonify` | MIDI i WAV z sesji |
| `myco plan` | podgląd kolejnych tur bez pomiaru |
| `myco power` | ile tur potrzeba, żeby wykryć efekt danej wielkości |
| `myco sessions` | lista sesji w katalogu |

Każde polecenie przyjmuje `--json` (wynik do dalszego przetwarzania),
`--config plik.toml` oraz `--simulate`. Przydatne przy próbach:
`--turn-scale 0.05` skraca wszystkie fazy tury dwudziestokrotnie, zachowując
proporcje.

## Granie na żywo

```bash
pip install -e ".[live]"                          # głośnik; MIDI: ".[midi]"
myco play --simulate --speed 60 --sound speaker   # próba bez sprzętu, tura w 20 s
myco play --host 192.168.1.42 --sound speaker     # z prawdziwą grzybnią
```

W fazie ciszy program pyta o rytm. Enter pozwala go wystukać dowolnym klawiszem
w takt odliczania, można też wpisać wzór (`x..x..x.`), `ai` (rytm dobiera AI),
`cisza` albo `koniec`. Zapis trwa w czasie namysłu, więc cisza tylko się
wydłuża.

Słychać trzy rzeczy: wybrany rytm, pojedyncze dźwięki z bieżącego poziomu
napięcia, a po fazie słuchania całą odpowiedź przyspieszoną 30 razy. W czasie
impulsów i minutę po nich instrument milczy, bo wtedy grałaby elektronika.
`--record plik.wav` zapisuje to, co słychać. `--sound` i `--record` działają też
w `myco run` i `myco listen`.

Rytmy człowieka mają w danych osobną etykietę (`human`) i nie wchodzą do
porównania AI z losowaniem.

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
tyle co faza bodźca. Uderzenie jest dwufazowym impulsem ±0,5 V.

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
   właśnie po to, żeby mieć to odniesienie.
5. Grupy porównujemy testem permutacyjnym z poprawką Benjaminiego-Hochberga,
   podając deltę Cliffa i przedział ufnosci bootstrap.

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

Te dwie cechy są konieczne, nie ozdobne. Bez nich agent znajduje najlepszy rytm,
gra go w kółko, grzybnia się przyzwyczaja i agent **przegrywa z losowaniem** —
dokładnie to działo się na symulatorze (przewaga −3,8 przy p = 0,03). Z nimi
agent uczy się, że powtarzanie szkodzi, i sam zaczyna mieszać rytmy.

Nagrody skalujemy medianą i MAD, a potem przycinamy do ±4. Rozkład odpowiedzi
ma ciężki ogon (pojedyncza tura potrafi dać z-score kilkudziesięciu), więc bez
tego kroku model uczyłby się głównie na wartościach odstających.

**Ważne zalecenie na etap 5.** Domyślnie agent maksymalizuje średnią po
czterech pudełkach z żywą grzybnią, a każde z nich reaguje na co innego. Przy
takim ustawieniu przewaga nad losowaniem jest z założenia mała. Jeśli chcesz
pokazać, że AI się uczy, ustaw nagrodę na jedno pudełko:

```toml
[ai]
reward_channel = "live1"
```

albo z linii poleceń: `myco run --reward-channel live1 ...`. Raport oceni wtedy
kryterium 3 właśnie na tym pudełku — porównywanie na pudełkach, których agent
nie optymalizował, zaniżałoby wynik.

Na symulatorze (8 przebiegów po 150 tur, ziarna 1–8) przewaga w drugiej połowie
sesji wynosi wtedy średnio +2,0 odchylenia, wobec +0,2 przy uśrednianiu po
czterech pudełkach. Pojedynczy przebieg potrafi wyjść na minus — pomiar jest
szumny, więc liczy się średnia z kilku. Dokładne liczby zależą też od wersji
numpy, więc testy sprawdzają wniosek, a nie konkretne wartości. Oba testy są w `tests/test_ai.py` i pilnują, żeby ten
wniosek został prawdą po zmianach w kodzie.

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
   przez próbkę.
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
   klawiaturze albo na padzie.
6. **Przerwanie jest natychmiastowe.** Ctrl+C kończy bieżącą turę i wysyła do
   układu polecenie `Z`, które gasi wyjścia i rozłącza multiplekser. Zamknięcie
   programu też to robi.
7. **Limit temperatury.** Program przerywa eksperyment, gdy podłoże przekroczy
   28°C, bo powyżej 30°C grzybnia ulega uszkodzeniu. Firmware dodatkowo ostrzega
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
  `configs/default.toml`, nie w kodzie.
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
  na udawanym układzie, ale nic nie działało jeszcze na fizycznym ESP32. Głośnik
  i port MIDI też nie były sprawdzone na prawdziwym urządzeniu.
- Czy grzybnia w ogóle odpowie na ±0,5 V. Dlatego symulator ma przełącznik
  `--response-strength 0`: scenariusz „etap 4 się nie udał" musi przechodzić
  przez cały program tak samo, bez wywrotki.
- Czy mocniejszy bodziec okaże się potrzebny, i czy wygra impuls elektryczny,
  czy stukanie (`mode = "tap"`). Oba tryby są zaimplementowane.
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
docs/hardware.md              schemat połączeń i próba na sucho
firmware/esp32/               firmware (PlatformIO) + test protokołu w C++
src/mycelial_orchestra/
    config.py                 konfiguracja i limity bezpieczeństwa
    rhythms.py                rytmy i ich cechy
    devices/                  symulator, ESP32, protokół, transport
    recording.py              zapis i odczyt sesji
    analysis.py               sygnał, skoki, odpowiedzi, porównanie grup
    stats.py                  testy permutacyjne i miary efektu
    drift.py                  test pamięci, AI kontra losowanie
    ai/                       model, agenci, plan tur
    sonify.py                 MIDI i WAV
    experiment.py             pętla tur
    report.py                 raport z kryteriami sukcesu
    cli.py                    polecenie myco
tests/                        160 testów, wszystkie bez sprzętu
```

## Rozwój

```bash
pytest -q                     # wszystkie testy (ok. 30 s)
pytest -q -m "not slow"       # bez testów symulujących setki tur
ruff check src tests && ruff format --check src tests
```

CI (GitHub Actions) uruchamia testy na Pythonie 3.11, 3.12 i 3.13, kompiluje
protokół firmware, próbuje zbudować firmware dla ESP32 i przeprowadza cały
eksperyment na symulatorze, zapisując raport jako artefakt.

Licencja: MIT.
