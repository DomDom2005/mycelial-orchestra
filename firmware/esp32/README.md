# Firmware ESP32

Odczyt ośmiu wejść różnicowych z czterech modułów ADS1115, generowanie impulsów
rytmu przez multiplekser CD74HC4067, odczyt temperatury i wilgotności z SHT31,
wysyłanie wszystkiego liniami tekstu przez USB albo Wi-Fi.

Bez zewnętrznych bibliotek: sterowniki ADS1115 i SHT31 są w `src/main.cpp` na
samym `Wire`, więc kompilacja nie zależy od wersji cudzych pakietów.

## Budowanie

```bash
pio run                    # kompilacja
pio run -t upload          # wgranie przez USB
pio device monitor -b 230400
```

Wariant z Wi-Fi (hasło przez zmienne środowiskowe, nie w repozytorium):

```bash
WIFI_SSID="nazwa-sieci" WIFI_PASS="haslo" pio run -e esp32dev-wifi -t upload
```

Po połączeniu układ wypisuje w logu swój adres IP i nasłuchuje na porcie 3333.
Z komputera: `myco run --host 192.168.1.42`.

## Test bez sprzętu

```bash
g++ -std=c++17 -Wall -Wextra -Werror -I src \
  test_native/test_protocol.cpp src/protocol.cpp -o mo_test && ./mo_test
```

Sprawdza parsowanie poleceń, limity bezpieczeństwa, bity rejestru konfiguracji
ADS1115, przeliczanie odczytów na mikrowolty i format wysyłanych linii.
To samo uruchamia CI oraz `tests/test_firmware_protocol.py` po stronie Pythona.

## Protokół

Jedna linia = jedna wiadomość, ASCII, koniec linii `\n`. Napięcia idą jako
liczby całkowite w mikrowoltach, żeby po obu stronach nie było błędów
parsowania liczb zmiennoprzecinkowych.

Od układu do komputera:

| Linia | Znaczenie |
|-------|-----------|
| `D <seq> <t_ms> <uv0> ... <uv7>` | próbka ośmiu kanałów; `nan`, gdy moduł nie odpowiada |
| `E <t_ms> <mdeg_c> <mpct_rh>` | temperatura (m°C) i wilgotność (m%) |
| `S <t_ms> <maska> <mv> <wzor>` | potwierdzenie zagranego rytmu |
| `L <t_ms> <poziom> <tekst>` | komunikat diagnostyczny |
| `R <token> <status>` | odpowiedź na polecenie (`OK` albo kod błędu) |
| `# <tekst>` | komentarz, pomijany |

Od komputera do układu:

| Linia | Znaczenie |
|-------|-----------|
| `C <token> <rate_mhz> <pga>` | ustaw próbkowanie (w milihercach) i zakres |
| `S <token> <maska> <mv> <pulse_ms> <slot_ms> <repeats> <wzor> [<siła> <długość>]` | zagraj rytm we wszystkich pudełkach z maski (bit n = wyjście n multipleksera, 255 = pudełka 0–7); `mv` = 0 oznacza stukanie. Siła i długość to po jednej cyfrze na pole: ile dziewiątych amplitudy i długości impulsu zagrać (9 = pełna wartość, 0 = pole bez uderzenia) |
| `Z <token>` | przerwij bodziec natychmiast |
| `I <token>` | przedstaw się |
| `P <token>` | ping |

Numer `seq` rośnie o jeden na próbkę. Dziura w numeracji mówi komputerowi, że
próbka przepadła — w zapisie pojawia się wtedy brak danych, a nie zmyślona
wartość.

## Limity bezpieczeństwa (`src/protocol.h`)

| Limit | Wartość | Po co |
|-------|---------|-------|
| `kMaxAmplitudeMv` | 1500 | nie podajemy do grzybni więcej niż ±1,5 V |
| `kMaxPulseMs` | 200 | jedna połówka impulsu |
| `kMinSlotMs` | 200 | najkrótsze pole rytmu |
| `kMaxDutyPercent` | 10 | udział czasu z włączonym napięciem |
| `kMaxRepeats` | 20 | długość całego rytmu |

Cyfry siły i długości mogą bodziec tylko osłabić, więc limity liczone dla pełnych
wartości obejmują też zagraną muzykę.

Układ odrzuca polecenia łamiące te limity, niezależnie od tego, co wyśle
komputer. W spoczynku oba wyjścia analogowe stoją na tym samym napięciu, więc
między elektrodami nie ma napięcia stałego, a każdy impuls kończy się powrotem
do tego stanu.
