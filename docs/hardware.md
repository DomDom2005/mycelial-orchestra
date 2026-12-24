# Układ: co z czym połączyć

Ten dokument opisuje jedno pudełko i całość ośmiu. Zanim cokolwiek podłączysz
do żywej grzybni, przeczytaj sekcję [Bezpieczeństwo elektryczne](../README.pl.md#bezpieczeństwo-elektryczne).

## Zasada

Każde pudełko ma pięć elektrod (igły ze stali nierdzewnej, bez powłoki):

| Elektroda | Do czego |
|-----------|----------|
| M+ | pomiar, wejście dodatnie ADS1115 |
| M− | pomiar, wejście ujemne ADS1115 |
| S+ | bodziec, wyjście z multipleksera przez opornik 10 kΩ |
| S− | bodziec, powrót do drugiego wyjścia analogowego przez opornik 10 kΩ |
| REF | punkt 1,65 V z dzielnika (patrz niżej), wbita z brzegu pudełka |

**REF nie idzie do masy.** Wyjścia impulsów stoją w spoczynku na 1,65 V, a S−
jest z pudełkiem połączone na stałe. Gdyby REF był na masie, przez próbkę
płynąłby bez przerwy prąd stały (1,65 V przez opornik 10 kΩ, do 165 µA), czyli
dokładnie to, czego unikamy impulsem dwufazowym. Dlatego REF bierzemy ze środka
dzielnika: opornik 10 kΩ od 3V3 do punktu środkowego, drugi 10 kΩ od punktu
środkowego do GND i kondensator 100 nF równolegle do tego drugiego. Ten sam
punkt trzyma wejścia ADS1115 w połowie zakresu, a one nie mierzą napięć poniżej
masy. Jeden dzielnik wystarczy na wszystkie pudełka.

Zanim podłączysz bodziec do grzybni, zmierz multimetrem napięcie między S− a
REF w spoczynku. Powinno być poniżej 0,05 V.

Pomiar i bodziec idą osobnymi parami, a elektrody pomiarowe są bliżej siebie
(ok. 2 cm) niż para stymulująca. Dzięki temu artefakt impulsu jest mniejszy, a
różnicowe wejście ADS1115 wycina zakłócenia wspólne dla obu igieł.

## Mapa kanałów

Cztery moduły ADS1115, każdy z dwoma wejściami różnicowymi. Adres ustawia się
nóżką ADDR.

| Kanał | Pudełko | Grupa | Adres I²C (ADDR) | Wejścia | Wyjście multipleksera |
|-------|---------|-------|------------------|---------|-----------------------|
| 0 | live1 | żywa grzybnia | 0x48 (GND) | AIN0−AIN1 | C0 |
| 1 | live2 | żywa grzybnia | 0x48 (GND) | AIN2−AIN3 | C1 |
| 2 | live3 | żywa grzybnia | 0x49 (VDD) | AIN0−AIN1 | C2 |
| 3 | live4 | żywa grzybnia | 0x49 (VDD) | AIN2−AIN3 | C3 |
| 4 | killed1 | zabita grzybnia | 0x4A (SDA) | AIN0−AIN1 | C4 |
| 5 | killed2 | zabita grzybnia | 0x4A (SDA) | AIN2−AIN3 | C5 |
| 6 | substrate1 | samo podłoże | 0x4B (SCL) | AIN0−AIN1 | C6 |
| 7 | substrate2 | samo podłoże | 0x4B (SCL) | AIN2−AIN3 | C7 |

Ta sama mapa jest w `configs/default.toml`. Jeśli przełożysz moduły, popraw
plik, a nie kod.

## Piny ESP32

| Pin | Funkcja |
|-----|---------|
| GPIO21 | SDA (I²C: cztery ADS1115 + SHT31) |
| GPIO22 | SCL |
| GPIO25 | DAC1, dodatnia połówka impulsu |
| GPIO26 | DAC2, ujemna połówka impulsu |
| GPIO18, 19, 23, 5 | wybór kanału multipleksera CD74HC4067 (S0–S3) |
| GPIO4 | EN multipleksera (stan niski włącza) |
| GPIO13 | tranzystor silniczka wibracyjnego (tryb „stukanie") |
| GPIO2 | dioda: świeci w czasie grania rytmu |

Kup klasyczne ESP32 z układem ESP-WROOM-32. Wersje S3 i C3 **nie mają wyjść
analogowych** (DAC), a na nich opiera się generowanie impulsów.

## Impuls

Impuls jest dwufazowy i symetryczny:

```
          +amp/2  ┌────┐
   DAC1          ─┘    └──── stan spoczynku (oba wyjścia na 1,65 V)
          −amp/2       ┌────┐
   DAC2          ──────┘    └────
                 │ 50 ms │ 50 ms │
```

Oba wyjścia stoją w spoczynku na tym samym napięciu (połowa zasilania), więc
między elektrodami nie ma napięcia stałego. Pierwsza połówka przepycha ładunek
w jedną stronę, druga oddaje go z powrotem. Ogranicza to elektrolizę i
osadzanie się metalu na igłach.

Prąd przez próbkę ogranicza opornik 10 kΩ w każdej linii. Przy 0,5 V daje to
najwyżej 50 µA, i to tylko w razie zwarcia elektrod. Firmware nie pozwoli na
amplitudę powyżej 1,5 V ani na impuls dłuższy niż 200 ms, ani na więcej niż 10%
czasu z włączonym napięciem (`firmware/esp32/src/protocol.h`).

## Zasilanie

ESP32 chodzi z powerbanku, a dane idą przez Wi-Fi albo przez USB do laptopa
pracującego **na baterii**. Nic w torze pomiarowym nie może być podłączone do
gniazdka: zasilacz impulsowy wprowadza zakłócenia 50 Hz i potencjalnie prąd
upływu przez próbkę.

## Próba na sucho (etap 1)

Zanim wbijesz igły w grzybnię:

1. Zamiast każdego pudełka podłącz opornik 100 kΩ między wejścia różnicowe, a
   wejście ujemne połącz z REF (inaczej wejścia wiszą w powietrzu).
2. Uruchom `myco doctor --port COM3`, żeby sprawdzić, czy wszystkie osiem
   kanałów odpowiada.
3. Uruchom `myco listen --port COM3 --hours 12 --out data/sucho`, a potem
   `myco analyze data/sucho --quality`.
4. Szum (`szum_mv`) powinien zejść poniżej 0,1 mV. Jeśli jest wyższy, sprawdź
   masę, długość przewodów i czy coś nie wisi na gniazdku.

Na sam początek, z jednym modułem ADS1115, służy `configs/koszyk1.toml`: jedno
pudełko i jeden opornik kontrolny.

W konfiguracji możesz oznaczyć takie kanały grupą `resistor`, żeby analiza
traktowała je jako kontrolę sprzętową.

## Pomiar w liczbach

Przy zakresie ±0,256 V jeden bit ADS1115 to około 7,8 µV. Firmware uśrednia po
8 pomiarów na kanał przy 128 próbkach na sekundę, co zajmuje około 64 ms na
kanał, czyli pół sekundy na komplet ośmiu. Zapisujemy jedną próbkę na sekundę,
bo skoki napięcia w grzybni trwają dziesiątki sekund do kilku minut; szybsze
próbkowanie zapisywałoby głównie szum.
