# GUI dj-digger — ręczna checklista E2E bez zakupów

Pierwotne opracowanie: **24.09.2026**, wersja **1.2.0**, `main` **1a7f54f79b0ec30e66ccedfb454a9f2e161677c0**. Zaktualizowano ścieżki menu i scenariusze playlist, preferencji oraz rozszerzenia.

To instrukcja testów, **nie raport z ich wykonania**. Checkbox zaznaczaj dopiero po uzyskaniu opisanego wyniku. Przy niepowodzeniu dopisz `FAIL`, przy braku danych/konta/sprzętu `NIE TESTOWANO`, a przy przeszkodzie po stronie serwisu `BLOKADA: powód`. Samo otwarcie okna nie zalicza pobierania, logowania ani eksportu.

Podstawą scenariuszy są bieżący kod i odpowiednie sekcje specyfikacji. Źródła znajdziesz na końcu dokumentu.

Bramki, koszyki i logowanie SoundCloud korzystają z rozszerzenia w przeglądarce. Przeglądarki z Flatpaka i Snapa nie uruchomią hosta.

Dostępność funkcji zależnych od SoundCloud, bramek i sklepów sprawdź podczas przebiegu na właściwym koncie i wersji rozszerzenia.

## Jak przeprowadzić testy

Najwygodniej wykonuj sekcje po kolei. Nazwy menu są podane po angielsku. Na czas pierwszego przebiegu wybierz `Settings → Preferences… → Appearance → Language → English`. Polski interfejs sprawdź osobno.

**Oddzielny, opcjonalny przebieg z zapisem na koncie.** W zwykłym przebiegu pomiń próby wymagające logowania, zgód, przekazywania danych osobowych, zmian playlist, repostów, działań bramek i koszyków. Wykonuj je tylko po wyraźnej zgodzie właściciela na konkretną czynność i konto testowe. Dotyczy to również sekcji 20 i 21. Użyj atrap do symulacji utraconych odpowiedzi. Nie powtarzaj próby o nieznanym skutku.

**Bez zakupów.** „Dodaj do koszyka” i „Pobierz / dodaj do koszyka” (D lub główny przycisk) mogą od razu zmienić koszyki Bandcamp i Beatport. Zatrzymaj się przed Checkout, zamówieniem, subskrypcją lub płatnością, również przy cenie zero. Po uzgodnionych próbach usuń tylko własne dodatki testowe.

Bramka może wysłać imię, e-mail lub komentarz oraz wykonać działania społecznościowe. Sprawdź ustawienia wcześniej. Test Soundiiz obejmuje przekazanie metadanych i podgląd. Zakończ go przed transferem.

Usuwanie i zastępowanie plików testuj **wyłącznie na kopiach przeznaczonych do zniszczenia**. Testy zapisujące statusy i usuwające playlisty wykonuj w profilu testowym.

### Profil testowy na obecnym Linuksie

Zamknij działające okna dj-digger. Uruchamiaj testy poniższą komendą, zawsze z tymi samymi ścieżkami. Zwykły skrót w menu aplikacji otwiera Twój normalny profil.

```bash
mkdir -p "$HOME/dj-digger-e2e"/{profile,media,downloads,exports,summaries}
XDG_DATA_HOME="$HOME/dj-digger-e2e/profile/data" \
XDG_CONFIG_HOME="$HOME/dj-digger-e2e/profile/config" \
XDG_CACHE_HOME="$HOME/dj-digger-e2e/profile/cache" \
XDG_STATE_HOME="$HOME/dj-digger-e2e/profile/state" \
dj-digger-gui
```

W `Settings → Preferences…` ustaw folder pobierania na `~/dj-digger-e2e/downloads`, a foldery skanowania i przypięte na `~/dj-digger-e2e/media`. **Zastąp domyślne foldery skanowania**, bo profil testowy nadal domyślnie wskazuje rzeczywiste Music i Downloads. Eksplorator też może je pokazywać; do prób wybieraj dodany folder testowy. Izolacja XDG nie izoluje kont w Twojej zwykłej przeglądarce ani koszyków na serwerach sklepów.

**Rozszerzenie a profil testowy.** Najbezpieczniej użyć osobnego użytkownika systemowego i testowego profilu przeglądarki. Uruchom przeglądarkę oraz GUI z tymi samymi zmiennymi XDG. Host przeglądarki potrzebuje tego samego katalogu konfiguracji i gniazda w katalogu uruchomieniowym. Samo rozdzielenie katalogów danych nie rozdziela gniazd. Nie kopiuj plików uwierzytelniających.

W polu e-mail domyślne `dj-digger@example.invalid` jest celowo nieprawidłowe. Do zapisu preferencji bez bramek wyczyść to pole; do testów wymagających e-maila podaj własny prawidłowy adres.

### Dane do przygotowania

| Symbol | Co przygotować | Do czego |
| --- | --- | --- |
| P1 | Publiczna playlista SoundCloud z co najmniej 25 dostępnymi utworami, kilkoma typami linków, różnymi długościami i gatunkami | Import, tabela, filtry, otwieranie, odtwarzanie |
| P2 | Druga playlista, zawierająca przynajmniej jeden ten sam utwór co P1 | Wspólny status, zmiana widoku |
| OWN | Własny profil SoundCloud, publiczna i prywatna playlista oraz osobna playlista do zmian | Import profilu, uwierzytelnienie, odświeżanie |
| FREE | Utwór z oficjalnym darmowym pobieraniem SoundCloud; osobny link do rzeczywistego pliku udostępnionego przez autora | Pobieranie przez konto i bez konta |
| GATE | Po jednym dostępnym przykładzie bramki Hypeddit, bramki e-mail, bramki z ręcznym krokiem/CAPTCHA oraz strony będącej tylko hubem sklepów | Automatyczna i ręczna obsługa bramek |
| SHOP | Bandcamp: pojedynczy produkt o stałej cenie, name-your-price, produkt już w koszyku; Beatport: link do utworu i wydania | Koszyk, ceny, ponowienia, playlisty |
| L1 | Kopie 8–15 własnych plików: WAV, AIFF/AIF, FLAC, MP3, M4A z AAC/ALAC, AAC; różne długości, mono/stereo, 44,1/48/96 kHz, 16/24 bit | Lokalne audio, analiza i eksport |
| L2 | Foldery zagnieżdżone, pusty folder, folder ze spacjami i polskimi znakami, ukryty podfolder, plik bez tagów | Eksplorator i nazwy |
| BIG | Folder z ponad 250 poprawnymi plikami audio; mogą to być kopie krótkiego własnego nagrania | Stronicowanie i zakres operacji |
| BAD | Kopia uszkodzonego pliku audio; tekst zapisany jako `.mp3`; folder chwilowo niedostępny | Obsługa błędów |
| DESTROY | Osobny podfolder z kopiami do usunięcia i zastępowania, bez jedynych egzemplarzy nagrań | Destrukcyjne operacje |
| REF | Własne nagranie o znanym tempie i tonacji, krótka cisza oraz utwór z tagami BPM/Key | Analiza, brak wyniku, priorytet metadanych |

Nie każda bramka lub awaria da się znaleźć na żądanie. Brak przykładu oznacz `NIE TESTOWANO`, zamiast uznawać daną ścieżkę za działającą. Nie traktuj HTML w `tests/fixtures/` jako gotowej strony do żywego logowania lub pobierania; wiele fixture wymaga atrap testowych.

Do TABLE-17 możesz zapisać poniższy tekst jako `~/dj-digger-e2e/summaries/literal.json` i zaimportować przez Library → Import saved summary. To sztuczny rekord wyłącznie do sprawdzenia tekstu i importu; adres `example.com` nie jest źródłem audio ani sklepem.

```json
{
  "others": [
    {
      "artist": "Zażółć & TEST",
      "title": "<b>TEST</b> — \"wersja, próbna\"",
      "track_url": "https://example.com/e2e-track",
      "shop_link": "https://example.com/e2e-link"
    }
  ]
}
```

## 1. Uruchomienie i podstawowa obsługa okna

- [ ] **START-01 — Pierwszy start.** Uruchom profil testowy. Poczekaj na koniec `Loading library…`. Oczekiwane: działające menu, pusty stan biblioteki i czytelne wskazanie, jak zacząć; brak zawieszenia.
- [ ] **START-02 — Ponowny start.** Zamknij przez `Library → Quit`, uruchom ponownie tą samą komendą. Oczekiwane: profil otwiera się bez błędu; później powtórz po zapisaniu playlist i ustawień. Nie wymagaj automatycznego odtworzenia ostatnio otwartego widoku.
- [ ] **START-03 — Małe okno.** Zmniejsz do około 760×520, rozwiń menu i otwórz formularz. Oczekiwane: dostępne przyciski zatwierdzania/anulowania, transport i poziome przewijanie tabeli; brak nachodzenia elementów uniemożliwiającego użycie.
- [ ] **START-04 — Rozmiar i podział.** Zmień szerokość panelu bocznego, rozmiar okna, ukryj panel `Ctrl+B`, uruchom ponownie. Oczekiwane: rozmiary i widoczność panelu są zapamiętane.
- [ ] **START-05 — Pusty wybór.** Wczytaj dane, usuń zaznaczenie `Esc`. Oczekiwane: przyciski wymagające utworów są wyłączone; komendy „all visible” mają odrębne pozycje. Sprawdź osobno pustą playlistę i pusty folder.
- [ ] **START-06 — Zamknięcie okna.** Sprawdź przycisk systemowy zamknięcia i `Ctrl+Q`. Oczekiwane: aplikacja kończy pracę, a ponowne uruchomienie działa. Test podczas operacji jest w sekcji 18.

## 2. Preferencje, język, motywy i formularze

- [ ] **SET-01 — Zapis ustawień.** `Settings → Preferences…`: ustaw testowe pobieranie, skanowanie, przypięte foldery, przeglądarkę i komentarze. Zapisz, otwórz ponownie, zrestartuj. Oczekiwane: wartości zachowane; pola wielowierszowe mają po jednej pozycji w wierszu.
- [ ] **SET-02 — Anulowanie.** Zmień kilka pól, wybierz Cancel. Oczekiwane: poprzednie wartości pozostają aktywne także po restarcie.
- [ ] **SET-03 — Błędny e-mail.** Wpisz `abc` lub adres z `.invalid`, spróbuj zapisać. Oczekiwane: błąd w formularzu, zachowane pozostałe wpisane wartości; po poprawieniu zapis działa.
- [ ] **SET-04 — Pusty folder pobierania.** Wyczyść pole i zapisz. Oczekiwane: odmowa zapisu z komunikatem, bez utraty pozostałych pól.
- [ ] **SET-05 — Wybór pliku/folderu.** Sprawdź Browse w preferencjach, imporcie i eksporcie, także z polskimi znakami/spacjami. Oczekiwane: właściwy typ systemowego okna, poprawna ścieżka po zatwierdzeniu, brak zmiany po anulowaniu.
- [ ] **SET-06 — Polski i angielski.** Zmień język w `Settings → Preferences… → Appearance → Language` i zapisz. Otwórz wszystkie menu, kontekstowe menu wiersza, formularz, pomoc i błędy. Etykiety i przyciski mają zmienić język, a polskie nazwy zmieścić się w menu. Teksty dostawców i część raportów usług mogą pozostać angielskie.
- [ ] **SET-07 — Trzy motywy.** W `Settings → Preferences… → Appearance → Theme` sprawdź Light, Dark i System. Oczekiwane: czytelne zaznaczenia, pola, placeholdery, checkboxy, nieaktywne pozycje, tooltipy, postęp pobierania i błędy. Przy System zmień motyw pulpitu i zanotuj reakcję.
- [ ] **SET-08 — Trwałość wyglądu.** Zapisz język i motyw, zrestartuj aplikację i otwórz Appearance. Sprawdź wygląd GUI i zapisane wybory.
- [ ] **SET-09 — Skróty podczas pisania.** W polu tekstowym wpisz litery `a d g k u s e n p m`, spacje i znaki `[]`. Oczekiwane: wpisywanie nie uruchamia akcji na utworach. Powtórz wewnątrz modalnego formularza.
- [ ] **SET-10 — Zgoda bramek.** Wyłącz i włącz `Allow social actions`, każdorazowo zapisując i otwierając ustawienia ponownie. Oczekiwane: wybór jest zachowany; wpływ na rzeczywistą bramkę sprawdź w GATE-04. Sam checkbox nie dowodzi wykonania ani niewykonania akcji w serwisie.

## 3. Dodawanie źródeł SoundCloud i odświeżanie

- [ ] **SC-01 — Publiczna playlista.** `Library → Import playlist from link…` / `A` / plus przy PLAYLISTS → wklej P1 → Add. Oczekiwane: zapis w panelu bocznym, tytuł i dostępne utwory; porównaj liczbę i dane z serwisem. Brakujące niedostępne pozycje zanotuj osobno.
- [ ] **SC-02 — Pojedynczy utwór.** Dodaj URL utworu. Oczekiwane: widok zawiera ten utwór i jego linki; można odtworzyć dostępny podgląd.
- [ ] **SC-03 — Różne kolekcje profilu.** Osobno dodaj URL profilu, `/tracks`, `/likes` i `/reposts`. Oczekiwane: każda kolekcja ładuje właściwe utwory; reposty nie są mylone z własnymi uploadami. Zapisz wynik każdej odmiany.
- [ ] **SC-04 — Ponowne dodanie.** Dodaj P1 drugi raz. Oczekiwane: aktualizacja tej samej zapisanej playlisty, bez niezamierzonego nowego duplikatu źródła i bez utraty statusów.
- [ ] **SC-05 — Przełączanie.** Dodaj P2, przechodź P1 → P2 → P1, także szybko podczas ładowania. Oczekiwane: tabela i nagłówek należą do ostatnio wybranego źródła.
- [ ] **SC-06 — Błędny adres.** Spróbuj pustego pola, tekstu niebędącego źródłem, niedostępnego URL i linku spoza obsługiwanych źródeł. Oczekiwane: walidacja lub czytelny błąd, możliwość poprawy, brak uszkodzenia wcześniej zapisanych playlist.
- [ ] **SC-07 — Odświeżenie.** Na własnej testowej playliście zmień zawartość w SoundCloud, wróć do GUI i naciśnij `R`. Oczekiwane: aktualna zawartość i zachowane statusy istniejących utworów.
- [ ] **SC-08 — Usunięcia lokalne a odświeżenie.** Usuń utwór z widoku przez `X`, potem odśwież źródło. Oczekiwane: lokalnie usunięty utwór nie wraca sam; przywróć go osobną komendą z sekcji 6.
- [ ] **SC-09 — Anulowanie importu.** Zacznij dłuższe zbieranie, kliknij Cancel. Oczekiwane: operacja kończy się po zatrzymaniu trwających zadań, GUI odzyskuje gotowość, nie zapisuje niepełnej nowej playlisty jako ukończonej.
- [ ] **SC-10 — Ścieżka do zapisanego HTML.** W `Import playlist from link…` podaj lokalną ścieżkę do zapisanej strony. Formularz ma poprosić o link do SoundCloud. Import playlist z poleceniami sprawdź w W18.

## 4. Import playlist całego profilu i konto SoundCloud

- [ ] **AUTH-01 — Logowanie.** `Settings → Preferences… → Accounts → Sign in…`. Jeśli Firefox lub przeglądarka z rozszerzeniem ma ważną sesję SoundCloud, token zostaje zapisany bez okna logowania. W przeciwnym razie w oknie roboczym otwiera się karta `soundcloud.com/signin` i logujesz się w niej. Sprawdź powrót do gotowego GUI, nazwę konta w preferencjach i brak komunikatu o zalogowaniu na dolnym pasku. Zweryfikuj sesję przez import własnej prywatnej playlisty lub oficjalny download.
- [ ] **AUTH-02 — Przerwane logowanie.** Rozpocznij logowanie (wylogowana przeglądarka) i anuluj operację w GUI. Oczekiwane: aplikacja nie pozostaje zajęta i można spróbować ponownie. Zamknięcie karty logowania (albo okna roboczego) kończy oczekiwanie od razu komunikatem „The SoundCloud sign-in tab was closed; no credentials were saved.”, a nie dopiero po 5 minutach; Cancel też działa.
- [ ] **AUTH-03 — Publiczny import profilu.** `Library → Import profile playlists…` → własny lub dostępny profil, private wyłączone. Oczekiwane: osobne playlisty w panelu i komunikat z liczbą oraz ścieżką raportu `profile-import-*.json`.
- [ ] **AUTH-04 — Porównanie profilu.** Porównaj zaimportowane publiczne playlisty, kolejność i liczby utworów z profilem. Powtórz import. Oczekiwane: brak powielania tych samych playlist; raport odróżnia sukces od niepełnej odpowiedzi.
- [ ] **AUTH-05 — Prywatne playlisty właściciela.** Zaloguj się jako właściciel OWN i zaznacz `Include private playlists`. Oczekiwane: import własnych prywatnych playlist, o ile API udostępnia komplet danych. Wynik wymaga rzeczywistego konta właściciela.
- [ ] **AUTH-06 — Odmowa prywatnego importu.** Powtórz bez logowania, a potem na cudzym profilu będąc zalogowanym na swoje konto. Oczekiwane: odmowa wymagająca sesji właściciela; brak deklaracji udanego importu prywatnych danych.
- [ ] **AUTH-07 — Nieprawidłowy profil.** W imporcie profilu podaj URL pojedynczego utworu. Oczekiwane: informacja, że źródło nie jest profilem; dotychczasowe playlisty pozostają.
- [ ] **AUTH-08 — Częściowy import i anulowanie.** Anuluj import wielu playlist. Oczekiwane: już zapisane kompletne playlisty mogą pozostać, a stare dane nie są zastępowane niekompletnym zestawem; można uruchomić import ponownie. Nie wymagaj końcowego raportu, jeśli przerwanie nastąpiło przed jego zapisem.
- [ ] **AUTH-09 — Wylogowanie.** W `Settings → Preferences… → Accounts` użyj przycisku `Sign out…`. Raz anuluj, drugi raz potwierdź. Sprawdź, czy po anulowaniu sesja działa i czy po potwierdzeniu chroniona akcja wymaga konta. Przeglądarka może zachować swoje cookies, a token w zmiennej środowiskowej może nadal obowiązywać — odnotuj taki przypadek.
- [ ] **AUTH-10 — Publiczne użycie bez konta.** Po wylogowaniu ponownie dodaj publiczne źródło. Oczekiwane: publiczne zbieranie nie wymaga konta użytkownika.

## 5. Tabela, filtry, zaznaczanie i układ kolumn

- [ ] **TABLE-01 — Pola i oznaczenia.** Na P1 porównaj Artist, Track name, Genre, Year, Label, Time i Stores z dostępnymi danymi źródła. W domyślnym układzie Status jest w pierwszej kolumnie. Czas ma format `m:ss` lub `h:mm:ss` od godziny, a sklepy mają etykiety. Dopuszczalne są puste pola, gdy źródło nie dostarcza wartości.
- [ ] **TABLE-02 — Wyszukiwanie.** `Ctrl+F` lub `/`: wyszukaj wykonawcę, fragment tytułu, dwa słowa, zmień wielkość liter. Oczekiwane: uwzględnione wszystkie słowa, brak rozróżniania wielkości liter; licznik visible/total reaguje.
- [ ] **TABLE-03 — Brak dopasowań.** Wpisz tekst nieobecny w danych. Oczekiwane: komunikat o filtrach, brak starych wierszy; wyczyszczenie przywraca listę.
- [ ] **TABLE-04 — Filtr sklepu.** Wybierz kilka sklepów. Wystarczy zgodność z jednym. Sprawdź do trzech znaków sklepów, licznik pozostałych i nazwy dostępne z klawiatury. Odznacz wszystkie, aby zobaczyć pełny zestaw.
- [ ] **TABLE-05 — Łączenie filtrów.** Włącz sklep, wyszukiwanie i Hide handled. Oczekiwane: spełnione wszystkie trzy warunki; wyłączenie jednego nie kasuje pozostałych.
- [ ] **TABLE-06 — Esc krok po kroku.** Przy zaznaczeniu, tekście wyszukiwania i filtrach naciskaj Esc. Oczekiwane: kolejno znika zaznaczenie, tekst wyszukiwania, następnie filtr sklepu i Hide handled.
- [ ] **TABLE-07 — Sortowanie.** Kliknij nagłówki Artist, Track name, Time, Year, a w lokalnym widoku BPM. Sprawdź kolejno sortowanie rosnące, malejące i powrót do kolejności źródła przy trzecim kliknięciu. Czas, rok i BPM sortują się liczbowo.
- [ ] **TABLE-08 — Wybór myszą.** Kliknij jeden wiersz, Ctrl+klik inne, Shift+klik dalszy. Oczekiwane: pojedynczy wybór, przełączanie elementów, rozszerzenie zakresu; akcje dotyczą rzeczywiście zaznaczonych utworów.
- [ ] **TABLE-09 — Wybór klawiaturą.** Przesuwaj się strzałkami, rozszerzaj Shift+↑/↓, użyj Ctrl+A przy aktywnym filtrze. Oczekiwane: zaznaczenie widocznych wierszy, bez objęcia ukrytych utworów.
- [ ] **TABLE-10 — Stabilne zaznaczenie.** Zaznacz rozpoznawalny utwór, zmień sortowanie, następnie status. Oczekiwane: operacja nadal dotyczy tego samego utworu, a nie dawnego numeru wiersza. Sprawdź też odfiltrowanie zaznaczonej pozycji.
- [ ] **TABLE-11 — Kopiowanie.** Zaznacz kilka pozycji, `Ctrl+C`, wklej do edytora. Oczekiwane: wykonawca i tytuł odpowiednich utworów, bez utraty polskich znaków. To nie jest skrót kopiowania ścieżki do audio.
- [ ] **TABLE-12 — Szerokości kolumn.** Przeciągnij separator, dwukliknij separator, użyj PPM nagłówka → Fit column / Fit all columns. Oczekiwane: zmiana szerokości bez przypadkowego sortowania; tekst i znaczniki mieszczą się lub można przewijać.
- [ ] **TABLE-13 — Ukrywanie i kolejność.** PPM nagłówka → ukryj kolumnę, potem przeciągnij nagłówek w inne miejsce. Dane, sortowanie i szerokości mają pozostać przy właściwej kolumnie. Track name jest zawsze widoczna. W lokalnym widoku sprawdź BPM i Key oraz włącz domyślnie ukryte kolumny Format i Comment.
- [ ] **TABLE-14 — Reset i restart.** Zmień szerokości i kolejność kolumn oraz szerokość panelu bocznego, a następnie wybierz `View → Reset layout` i sprawdź powrót do wartości domyślnych. Ustaw własny układ, ukryj kolumnę przez `View → Columns` i zrestartuj. Sprawdź trwałość zmian.
- [ ] **TABLE-15 — Menu kontekstowe.** PPM na niezaznaczonym wierszu, potem na wierszu należącym do wielokrotnego zaznaczenia. PPM na zaznaczonym wierszu zachowuje grupę. Porównaj dostępne akcje z menu otwartym przez **More actions** i Shift+F10 przy tym samym zaznaczeniu.
- [ ] **TABLE-16 — Kompaktowy pasek.** Zmniejsz szerokość panelu utworów. Na szerokim pasku podstawowe akcje mają ikony z podpowiedziami. Na wąskim pasku dostępne akcje podstawowe przechodzą do **More actions**, a filtry pozostają dostępne.
- [ ] **TABLE-17 — Tekst specjalny.** Zaimportuj testowy JSON z tytułem zawierającym `<b>TEST</b>`, `&`, cudzysłowy i polskie znaki. Oczekiwane: dosłowny tekst, bez interpretacji HTML, uszkodzenia menu lub niezamierzonej nawigacji.
- [ ] **TABLE-18 — Kolory i dolny pasek.** W różnych motywach i parach kolorów rozróżnij zaznaczenie, fokus, odtwarzanie i statusy po tekście lub ikonach. Porównaj liczniki widocznych, wszystkich, posiadanych i pominiętych. Sprawdź dostępność podpisu Peregrin i odnośnika Instagram oraz miejsce na postęp i Cancel przy wąskim oknie.

## 6. Statusy, usuwanie z playlisty i przywracanie

- [ ] **STATE-01 — Pięć stanów.** Na nowym utworze sprawdź kolejno New, Played po odsłuchu, Opened po otwarciu linku (O), Owned po G bez pliku i Skipped po K. Pierwsze U odsłania Owned, drugie przywraca New. Porównaj liczniki.
- [ ] **STATE-02 — Status grupy.** Zaznacz kilka utworów o różnych statusach, nadaj im G lub K. Oczekiwane: zmieniają się tylko wybrane, widoczne cele.
- [ ] **STATE-03 — Cofanie.** Po zmianie pojedynczej i grupowej użyj Ctrl+Z. Oczekiwane: przywrócone wcześniejsze statusy wszystkich elementów danej operacji, także gdy wcześniej były różne. Historia cofania dotyczy bieżącej sesji.
- [ ] **STATE-04 — Hide handled.** Włącz H, nadaj G/K widocznej pozycji. Oczekiwane: znika z widoku; U po wyłączeniu H i ponowne H pokazuje ją jako nieobsłużoną.
- [ ] **STATE-05 — Wspólny utwór.** Ustaw Owned w P1, potem K w P1. Po restarcie wszystkie powtórzenia w P1 mają Skipped, w P2 nadal Owned. Shift+U po potwierdzeniu przywraca New w P2 i zachowuje Skip w P1 oraz powiązania plików. U w P1 odsłania New.
- [ ] **STATE-06 — Anulowane usunięcie wiersza.** W playliście SoundCloud naciśnij X lub Delete, anuluj. Oczekiwane: lista bez zmian.
- [ ] **STATE-07 — Usunięcie i przywrócenie.** Potwierdź usunięcie kilku wierszy ze zwykłej playlisty, zrestartuj, potem wybierz `Restore removed tracks…` w menu tej playlisty w panelu bocznym. Przywrócenie ma odzyskać pozycje w lokalnym zapisie playlisty.
- [ ] **STATE-08 — Usunięcie całej playlisty.** PPM playlisty → Delete playlist lub Shift+X: najpierw Cancel, potem Delete na playliście testowej. Oczekiwane: po potwierdzeniu znika zapis w panelu; audio na dysku i oryginalna playlista w serwisie nie są kasowane.
- [ ] **STATE-09 — Własny plik.** Na pozycji CSV bez pliku anuluj G, potem oznacz ją bez pliku. Sam status nie umożliwia odsłuchu. F pozwala wskazać i zmienić plik. Sprawdź odsłuch, analizę i eksport. Shift+F po potwierdzeniu odłącza plik, zachowując status i nagranie na dysku. Ctrl+Z przywraca powiązanie.
  - W folderze testowym odłącz zindeksowany plik, zmień jego nazwę w bibliotece i dodaj pod starą nazwą inne nagranie. Wróć do playlisty i naciśnij Ctrl+Z. Sprawdź ścieżkę i odsłuch oryginału pod nową nazwą. Powtórz po zastąpieniu pliku przez F zamiast odłączenia.
- [ ] **STATE-10 — Grupa.** G → Choose folder… na pozycjach z jednoznacznym, wielokrotnym i brakującym dopasowaniem. Anulowanie pozostawia stan bez zmian. Po potwierdzeniu wszystkie są Owned, tylko pewne dopasowania otrzymują nowe pliki. Cofnij całość jednym Ctrl+Z.

## 7. Eksplorator i lokalne playlisty

- [ ] **LOCAL-01 — Dodanie folderu.** Plus przy FOLDERS / Ctrl+O → wybierz L1. Oczekiwane: folder zostaje przypięty i otwarty, nazwy pojawiają się przed zakończeniem uzupełniania metadanych.
- [ ] **LOCAL-02 — Ten sam folder ponownie.** Dodaj L1 drugi raz i użyj Pin folder. Oczekiwane: brak zbędnych duplikatów przypięcia; wpis pozostaje po restarcie.
- [ ] **LOCAL-03 — Drzewo.** Rozwijaj i zwijaj L2. Oczekiwane: wcięcia, strzałki tylko dla widocznych podfolderów, możliwość wyboru folderu zawierającego tylko pliki; ukryte podfoldery nie są wyświetlane.
- [ ] **LOCAL-04 — Pusty/niedostępny folder.** Otwórz pusty folder, potem odłączony lub pozbawiony dostępu testowy folder. Oczekiwane: pusty stan albo jawny błąd dostępu, bez podstawiania zawartości innego folderu.
- [ ] **LOCAL-05 — Właściwe podświetlenie.** Wybierz podfolder, następnie playlistę SoundCloud. Oczekiwane: podświetlony folder odpowiada aktualnemu widokowi, a po wejściu na playlistę jego wybór znika.
- [ ] **LOCAL-06 — Typy plików.** Otwórz L1. Oczekiwane: widoczne rozpoznawane rozszerzenia WAV/AIF/AIFF/MP3/FLAC/FLA/M4A/AAC/MP4; pliki nieaudio nie stają się utworami. OGG i samodzielne `.alac` nie należą do obecnej listy rozszerzeń tego eksploratora.
- [ ] **LOCAL-07 — Stronicowanie.** Otwórz BIG, przejdź Next page i Previous page. Oczekiwane: zakresy po maksymalnie 250 plików, poprawny licznik i wyłączone przyciski na końcach. Wyszukiwanie tabeli obejmuje wczytaną stronę, nie cały folder.
- [ ] **LOCAL-08 — Odświeżenie folderu.** Dodaj lub przenieś testowy plik w menedżerze plików, wróć i naciśnij R. Oczekiwane: tabela odzwierciedla rzeczywistą zawartość.
- [ ] **LOCAL-09 — Zapis lokalnej playlisty.** Zaznacz 2–3 pliki i wybierz z menu wierszy `Add to playlist → Create playlist from selection…`. Wpisz nazwę. Sprawdź wpis w panelu, odtwarzanie oraz BPM/Key po ponownym otwarciu. Utwórz drugą playlistę o tej samej nazwie i sprawdź, że obie zachowują osobną zawartość.
- [ ] **LOCAL-10 — Dopisanie i playlista mieszana.** Wyślij pliki z innego folderu przez `Add to playlist` do istniejącej playlisty oznaczonej DJ Digger. Posortuj utwory na P1, zaznacz kilka i przeciągnij je na ten sam wpis w panelu. Sprawdź kolejność dopisania zgodną z tabelą źródła, brak duplikatów po ponownej wysyłce oraz skład po restarcie. Eksport z menu mieszanej playlisty ma podać liczbę plików lokalnych i objąć tylko je. Dla playlisty z samymi utworami SoundCloud akcja ma być wyłączona.
- [ ] **LOCAL-11 — Usuwanie z lokalnej playlisty.** Nadaj testowej pozycji status. Użyj `Remove from playlist…` i sprawdź, że pozycja zniknęła, a wspólny status i plik zostały zachowane. Sprawdź przywrócenie przez `Restore removed tracks…`. Potem usuń całą testową playlistę przez `Delete playlist…` w panelu i sprawdź, że znika tylko wpis, a pliki i statusy pozostają.
- [ ] **LOCAL-12 — Odpięcie.** W Preferences usuń testowy katalog z Pinned folders i zapisz. Oczekiwane: znika dodatkowe przypięcie, folder i pliki pozostają; domyślne korzenie Music/Downloads mogą nadal być widoczne.

## 8. Skanowanie i dopasowanie posiadanych plików

- [ ] **SCAN-01 — Pełne dopasowanie.** W testowym katalogu skanowania umieść kopię nazwaną `Wykonawca - Tytuł.mp3`, zgodną z P1. Otwórz P1 → `Library → Scan local library`. Oczekiwane: tylko plik o tej samej nazwie i wersji przypisuje się sam i może oznaczyć got, pozostałe czekają w `Library → Check found files (N)…`; odtwarzanie korzysta z pliku lokalnego.
- [ ] **SCAN-02 — Sam tytuł.** Użyj unikalnej nazwy zgodnej tylko z tytułem, co najmniej sześć znormalizowanych znaków. Oczekiwane: brak `got`; ścieżka widoczna, a Play odtwarza znaleziony plik lokalnie. Download nadal pobiera źródło zdalne i nie oznacza utworu jako posiadanego.
- [ ] **SCAN-03 — Niejednoznaczność.** Umieść dwie podobnie nazwane wersje utworu. Oczekiwane: brak arbitralnego wyboru niejednoznacznej wersji jako pewnego dopasowania.
- [ ] **SCAN-04 — Skasowany plik testowy.** Po poprawnym dopasowaniu usuń kopię i wykonaj pełny skan czytelnego folderu. Oczekiwane: nieaktualne powiązanie zostaje wycofane; ręcznie nadany got nie powinien być kasowany jak status pochodzący wyłącznie z pliku.
- [ ] **SCAN-05 — Niedostępny nośnik.** Po dopasowaniu odłącz testowy nośnik lub zablokuj dostęp do folderu i skanuj. Oczekiwane: brak traktowania samej niedostępności jako dowodu usunięcia wszystkich plików. Przywróć dostęp i sprawdź ponownie.
- [ ] **SCAN-06 — Anulowanie i UI.** Zacznij skan dużego testowego drzewa, zmieniaj widoki i anuluj. Oczekiwane: responsywne okno, zachowane już zapisane wyniki; późniejszy skan może dokończyć pracę.

## 9. Odtwarzanie, waveform i sterowanie

- [ ] **PLAY-01 — Lokalny plik.** Zaznacz plik L1, Space. Oczekiwane: słyszalny dźwięk, tytuł, czas, znacznik odtwarzanego wiersza i waveform. Sam ruch licznika nie wystarcza.
- [ ] **PLAY-02 — Podgląd SoundCloud.** Zaznacz dostępny zdalny utwór bez lokalnego dopasowania, uruchom Space. Oczekiwane: słyszalny podgląd; test nie powinien tworzyć pełnego pobrania i oznaczać got.
- [ ] **PLAY-03 — Wszystkie wejścia.** Powtórz play/pause przez Space, przycisk transportu, Playback i dwuklik wiersza. Oczekiwane: spójny cel i stan, bez nakładających się strumieni.
- [ ] **PLAY-04 — Inny zaznaczony utwór.** Podczas A zaznacz B i naciśnij Space, potem ponownie. Oczekiwane: najpierw start B, potem jego pauza; podpis/ikona przycisku odpowiadają celowi.
- [ ] **PLAY-05 — Bez zaznaczenia.** Podczas odtwarzania wyczyść wybór Esc i użyj Space. Oczekiwane: pauza/wznowienie już załadowanego utworu. Sprawdź również po kliknięciu panelu bocznego.
- [ ] **PLAY-06 — Pauza przed waveformem.** Otwórz dłuższy lokalny plik, szybko zapauzuj. Oczekiwane: waveform może dokończyć generowanie także w pauzie; dźwięk nie wznawia się sam.
- [ ] **PLAY-07 — Przewijanie.** Użyj `[` i `]`, kliknij waveform, przeciągnij do nowego miejsca. Dźwięk i licznik mają odpowiadać nowej pozycji, a znacznik ma podążać za przeciąganiem.
- [ ] **PLAY-08 — Szybkie seeki i granice.** Kilka razy szybko przewiń, także przed początek i poza koniec. Oczekiwane: ostatecznie liczy się ostatni cel, przesunięcia sumują się, pozycja pozostaje w granicach nagrania i UI reaguje.
- [ ] **PLAY-09 — Następny/poprzedni.** Na krótkiej liście użyj N/P i przycisków; pozwól jednemu utworowi skończyć się naturalnie. Oczekiwane: poprawne przejście w kolejności widoku z chwili uruchomienia; na końcu brak zapętlenia nieistniejącego utworu.
- [ ] **PLAY-10 — Głośność i mute.** Suwak, `-`, `=`, M, ponownie M. Oczekiwane: słyszalna zmiana, wyciszenie i powrót; poziom nie wychodzi poza 0–100%. Po restarcie poziom zachowany, samo mute nie musi być zachowane.
- [ ] **PLAY-11 — Stop.** S lub Stop podczas grania i generowania waveformu. Oczekiwane: cisza, zwolniony utwór, kompaktowy transport; opóźniony waveform nie przywraca zakończonego odtwarzania.
- [ ] **PLAY-12 — Szybka zmiana utworu/widoku.** Uruchamiaj kolejno kilka plików, przełącz playlistę/folder. Oczekiwane: brak nakładania audio i waveformu innego utworu; błędy nowego źródła nie niszczą stanu nadal działającego odtwarzacza.
- [ ] **PLAY-13 — Uszkodzone/niedostępne audio.** Spróbuj BAD oraz zdalnego utworu bez obsługiwanego podglądu. Oczekiwane: informacja o błędzie, brak fałszywego sukcesu; następny poprawny plik daje się odtworzyć. AAC/Opus HLS, zaszyfrowane streamy i snippet-only nie są gwarantowanym pełnym preview.
- [ ] **PLAY-14 — Praca równoległa.** Podczas grania filtruj, zmieniaj motyw, statusy, otwieraj menu, rozpocznij analizę lub download. Oczekiwane: sterowanie pozostaje dostępne, brak niezamierzonych przerw.
- [ ] **PLAY-15 — Urządzenie audio.** Zmień wyjście w ustawieniach systemu, podłącz/odłącz słuchawki. Oczekiwane do oceny: sensowne odtwarzanie albo czytelny błąd i możliwość odzyskania działania. GUI nie ma osobnego wyboru urządzenia; zachowanie sprzętu wymaga ręcznej weryfikacji.
- [ ] **PLAY-16 — Kolejka.** Włącz utwór w P1. Sprawdź przesunięcie pojedynczego zaznaczenia po przejściu do następnego. Potem zaznacz inną grupę, zmień sortowanie, filtr i przejdź do P2. N i P nadal prowadzą po kolejce P1 bez zmiany widoku i przejęcia innego zaznaczenia.
- [ ] **PLAY-17 — Waveform i puls.** Podczas ładowania odtworzony fragment pozostaje jasny. Porównaj fragmenty ze stopą, długim basem i ciszą. Oceń zgodność pulsu ze stopą także po przewinięciu.

## 10. Otwieranie linków

- [ ] **LINK-01 — Pojedynczy link.** Na P1 wybierz utwór i naciśnij O. Oczekiwane: jeden wybrany adres w skonfigurowanej przeglądarce oraz właściwy status opened, bez automatycznego finalizowania czegokolwiek.
- [ ] **LINK-02 — Sklep wybrany filtrem.** Na utworze mającym dwa sklepy wybierz filtr jednego z nich i O. Oczekiwane: otwiera się ten sklep.
- [ ] **LINK-03 — Grupa i wszystkie widoczne.** Porównaj O przy kilku zaznaczonych i Shift+O po zawężeniu filtrem. Oczekiwane: odpowiednio wybrane lub wszystkie widoczne pozycje, maksymalnie jeden kwalifikujący się link na utwór.
- [ ] **LINK-04 — Potwierdzenie ponad 20.** Na ponad 20 kwalifikujących się pozycjach użyj Shift+O. Oczekiwane: lista adresów do zatwierdzenia. Wybierz Cancel i sprawdź, że nie otwarto kart. Do sprawdzenia samego progu nie musisz uruchamiać całej grupy.
- [ ] **LINK-05 — Brak sklepu.** Otwórz utwór no-link. Oczekiwane: jego strona SoundCloud, jeżeli jest dostępnym linkiem zapasowym, bez wymyślonego adresu zakupu.
- [ ] **LINK-06 — Wyszukiwanie i link do SoundCloud.** W menu pojedynczego pliku użyj `Find in stores` i wybierz jeden ze sklepów i sprawdź, czy wynik wyszukiwania uwzględnia wykonawcę i tytuł. Dla utworu SoundCloud wybierz `More → Open track in SoundCloud` i porównaj adres z oryginałem. Obie akcje mają zachować status utworu.

## 11. Pobieranie plików i kopiowanie lokalnych

- [ ] **DL-01 — Bezpośredni darmowy plik.** Na odpowiednim FREE użyj D. Oczekiwane: plik w testowym folderze pobierania/podfolderze playlisty, poprawny dźwięk przy późniejszym odtworzeniu i got dopiero po ukończeniu.
- [ ] **DL-02 — Oficjalny download SoundCloud.** Wybierz utwór z włączonym pobieraniem autora; sprawdź przed logowaniem i po zalogowaniu. Oczekiwane: wymagane konto jest zgłoszone, po spełnieniu warunku pobranie może zostać ponowione. Nie zastępuj tego testu nagrywaniem podglądu.
- [ ] **DL-03 — Folder playlisty i nazwy.** Pobierz z playlisty o nazwie zawierającej spacje/polskie znaki; jeżeli masz własną, sprawdź też znaki niedozwolone w nazwach plików. Oczekiwane: bezpieczna nazwa podfolderu, bez wyjścia poza cel i bez wielokrotnego dodawania tej samej nazwy folderu.
- [ ] **DL-04 — Nazwa już zajęta.** Umieść w celu testowy plik o przewidywanej nazwie, następnie pobierz inny plik o tej nazwie. Oczekiwane: brak nadpisania poprzedniego pliku, nowa unikalna nazwa. Powtórny D dla już dopasowanego pliku może jedynie potwierdzić lokalne posiadanie.
- [ ] **DL-05 — Plik już posiadany.** Zaznacz utwór z przypisanym plikiem i naciśnij D. Oczekiwane: raport pokazuje go w „Pominięte”, bez pobierania i bez kopii w folderze docelowym.
- [ ] **DL-06 — Zaznaczenie kontra cały widok.** Użyj D na dwóch pozycjach. Potem odznacz wszystko, zawęź listę i użyj głównego przycisku. Oczekiwane: najpierw tylko zaznaczone, potem wszystkie widoczne, których nie masz i nie pominięto; liczba na przycisku zgadza się z raportem. Bez zaznaczenia D nic nie robi.
- [ ] **DL-07 — Pasek postępu.** Pobierz większy dozwolony plik, przewijaj tabelę i zmieniaj szerokości kolumn. Oczekiwane: postęp przypisany do właściwego utworu, czytelny procent i zaznaczenie; po ukończeniu znika stan „w trakcie”.
- [ ] **DL-08 — Anulowanie grupy.** Anuluj, gdy część plików już się pobrała. Oczekiwane: ukończone pozostają poprawne, nieukończone nie są przedstawione jako got; po zakończeniu porządkowania można pobierać ponownie.
- [ ] **DL-09 — Błąd sieci/miejsca/dostępu.** Na testowym celu przerwij sieć lub użyj folderu bez zapisu. Oczekiwane: błąd w Messages/Diagnostics, brak uszkodzonego pliku pod finalną nazwą i brak fałszywego got. Brak miejsca testuj tylko na małym, osobnym nośniku/obrazie, nie przez zapełnianie systemowego dysku.
- [ ] **DL-10 — HTML zamiast pliku.** Jeżeli masz kontrolowany adres download zwracający stronę błędu zamiast audio, spróbuj D. Oczekiwane: odrzucenie odpowiedzi, nie zapis strony jako działającego MP3. Bez takiego źródła oznacz NIE TESTOWANO.
- [ ] **DL-11 — Zmiana widoku podczas pobierania.** Rozpocznij w P1 i przejdź do P2. Oczekiwane: operacja zachowuje pierwotny cel i folder; postęp P1 nie pojawia się na obcych wierszach P2. Po powrocie/restartcie ukończone pliki i statusy są dostępne.
- [ ] **DL-12 — Niepełny wynik grupy.** Użyj grupy z działającym i niedziałającym źródłem. Oczekiwane: sukces jednego nie ukrywa awarii drugiego; porównaj dysk, statusy i Messages. Obecny GUI nie pokazuje pełnego zbiorczego raportu wszystkich zdarzeń DownloadWorkflow.

## 12. Bramki i huby — bez zakupu

- [ ] **GATE-01 — Sam hub sklepów.** Dodaj źródło prowadzące do strony z linkami do sklepów, bez downloadu. Oczekiwane: rozpoznane linki albo wyjaśniony brak możliwości pobrania; sam hub nie staje się plikiem audio.
- [ ] **GATE-02 — Prosty Hypeddit.** D na bramce bez ręcznego kroku. Oczekiwane: dozwolone rozwiązanie bramki, plik przechodzi zwykłą walidację i uzyskuje got; podgląd HTML nie jest wynikiem.
- [ ] **GATE-03 — Brak profilu i e-mail.** Na atrapie Hypeddit bez sieci anuluj uzupełnianie profilu. Sprawdź brak wysyłki. Uzupełnij profil danymi testowymi i wznów próbę. Niech atrapa zwróci przy weryfikacji e-maila HTTP 200 z `{}` bez CAPTCHA. Sprawdź osobno pobieranie i pobieranie z koszykiem. W każdej próbie ma być jedno zapytanie o e-mail, bez odblokowania pliku, ponowienia ani otwierania formularza w przeglądarce.
- [ ] **GATE-04 — Wyłączone kroki społecznościowe.** Wyłącz zgodę, uruchom bramkę deklarującą takie kroki. Oczekiwane: automatyka nie traktuje starej zgody jako aktualnej; pojawia się odmowa albo ręczna ścieżka. Nie wykonuj ręcznie działań, których nie chcesz.
- [ ] **GATE-05 — CAPTCHA/nieobsługiwany krok.** Użyj bramki wymagającej człowieka. Oczekiwane: okno robocze rozszerzenia pojawia się na wierzchu (to samo, w którym działał ukryty przebieg), możliwość samodzielnego ukończenia lub przerwania, bez pozorowania rozwiązanej CAPTCHA.
- [ ] **GATE-06 — Wiele kart ręcznych.** Uruchom kilka bramek z ręcznymi krokami. Ukończ jedną, zamknij drugą, pozostaw trzecią. Oczekiwane: zamknięcie jednej nie niszczy pozostałych; pobrany plik zachowuje sukces, zamknięta niedokończona ścieżka ma właściwy wynik.
- [ ] **GATE-07 — Popup i karta nadrzędna.** Jeśli bramka otworzyła własny popup, zamknij kartę nadrzędną i spróbuj ukończyć w popupie. Oczekiwane: wynik należy do właściwego utworu, o ile popup nadal jest częścią tego procesu; brak przejmowania pobrań z obcych kart.
- [ ] **GATE-08 — Anulowanie ręcznej partii.** Cancel w GUI podczas ręcznego okna. Oczekiwane: ukończone pliki zachowane; reszta anulowana, a nie uznana za udane pobranie; okno/operacja daje się zakończyć.
- [ ] **GATE-09 — Limit ręcznej partii.** Jeśli masz ponad osiem bramek wymagających przeglądarki, uruchom grupę. Oczekiwane: najwyżej osiem trafi do tej partii przeglądarkowej; pozostałe nie uzyskują fałszywego got. GUI może nie pokazać osobnego licznika odroczonych.
- [ ] **GATE-10 — Pozostałe resolvery.** Osobno sprawdź dostępne darmowe przykłady Droploud, GateRush, MediaFire, Dropbox i Google Drive. Dla każdego zapisz: plik pobrany i odtwarzalny / blokada dostawcy / błąd. GateRush może przesłać e-mail i włączony komentarz.
- [ ] **GATE-11 — Zmieniona/niedostępna bramka.** Użyj wygasłego lub odrzuconego źródła. Oczekiwane: wyjaśnienie awarii lub ręczna ścieżka, nigdy „sukces” bez pliku. Nie uznawaj pojedynczego błędu antybotowego za dowód awarii wszystkich bramek.
- [ ] **GATE-12 — Powrót z bramki.** Po darmowym pobraniu wróć do GUI, odtwórz wynik lokalnie, uruchom aplikację ponownie. Oczekiwane: trwały status i dostępna lokalna ścieżka, bez potrzeby ponownego przechodzenia bramki dla tej kopii.
- [ ] **GATE-13 — Akcje na kontach z przeglądarki.** Przy włączonym `Allow social actions` uruchom bramkę z krokiem Connect (Spotify, Deezer, Apple Music lub Threads) w przeglądarce zalogowanej u dostawcy, który kiedyś autoryzował Hypeddit. Oczekiwane: Connect przechodzi bez pytania, a Hypeddit może wykonać follow/save na Twoim koncie (opis tego skutku jest w Settings przy przełączniku). Powtórz z wyłączonym przełącznikiem: żaden krok społecznościowy nie jest klikany, bramka idzie do okna roboczego. Zgody dostawcy (np. Agree) klika człowiek; użyj konta, na którym follow/save nie szkodzi.
- [ ] **GATE-14 — ToneDen jak brak linku.** Otwórz playlistę z utworem, którego jedyny link prowadzi do ToneDen (np. `toneden.io/badcomputer/post/bad-computer-4me`), także zapisaną wcześniej. Oczekiwane: pusta komórka sklepu, filtr „No link” pokazuje ten utwór, brak bramki ToneDen na liście i w pobieraniu; utwór z drugim linkiem pokazuje tylko ten drugi.

## 13. BPM, tonacja i ręczne poprawki

- [ ] **ANA-01 — Tagi przed analizą.** Otwórz plik REF z BPM/Key w tagach i `Edit BPM / key…` / E. Oczekiwane: wartości z pliku oraz informacja o źródle każdego pola. Samo otwarcie folderu nie rozpoczyna analizy BPM.
- [ ] **ANA-02 — Analiza jednego.** Wybierz lokalny plik → Analyze BPM / key. Oczekiwane: wynik w tabeli, krótki komunikat o liczbie tonacji/braków/błędów, możliwość odtworzenia pliku.
- [ ] **ANA-03 — Grupa.** Zaznacz kilka plików z różnych formatów i analizuj. Oczekiwane: niezależne wyniki i brak nadpisywania ręcznych wartości; błędny plik nie kasuje wyników poprawnych.
- [ ] **ANA-04 — Cały folder.** W BIG ustaw filtr i zaznacz jeden utwór, potem użyj `Analyze folder` z menu folderu w panelu bocznym. Analiza ma objąć bezpośrednie pliki audio folderu, również poza stroną i filtrem.
- [ ] **ANA-05 — Jakość oszacowania.** Porównaj REF ze znanym BPM/tonacją. Zapisz różnicę, także rozpoznanie połowy/podwójnego tempa. To osobna ocena jakości estymacji; aplikacja nie deklaruje zweryfikowanej dokładności ani procentowej pewności.
- [ ] **ANA-06 — Cisza i brak jednoznacznej tonacji.** Analizuj ciszę i materiał bez wyraźnego rytmu/tonacji. Oczekiwane: może pozostać brak wyniku z przyczyną w raporcie; brak tonacji nie jest automatycznie błędem przetwarzania.
- [ ] **ANA-07 — Ręczna zmiana.** E → ustaw BPM i tonację z listy → Save. Oczekiwane: tabela natychmiast pokazuje nowe wartości; formularz po ponownym otwarciu oznacza Manual. Tonacje mają etykiety klasyczne i Camelot.
- [ ] **ANA-08 — ×2, ÷2 i walidacja.** Sprawdź przyciski mnożenia/dzielenia. Spróbuj BPM 0, ponad 999 i wartości nienumerycznej. Oczekiwane: poprawne przeliczenie oraz odmowa nieprawidłowej wartości z zachowaniem formularza.
- [ ] **ANA-09 — Wyczyść ręczne wartości.** Clear manual values → Save. Oczekiwane: powrót do aktualnej analizy, następnie tagów lub braku wartości, zależnie od dostępnych danych.
- [ ] **ANA-10 — Trwałość i ponowna analiza.** Zapisz ręczne wartości, uruchom analizę ponownie, zamknij i otwórz folder oraz aplikację. Oczekiwane: ręczne wartości mają pierwszeństwo i nie znikają; automatyczne wyniki też pozostają dostępne bez obowiązkowej reanalizy.
- [ ] **ANA-11 — Niezmieniony plik audio.** Przed analizą i ręczną edycją zapisz sumę pliku narzędziem systemowym, porównaj po. Oczekiwane: oryginalne audio i tagi nie są przepisywane; wyniki aplikacji trafiają do jej bazy.
- [ ] **ANA-12 — Anulowanie i raport.** Anuluj analizę grupy po kilku wynikach. Oczekiwane: zakończone wiersze pozostają, procesy analizy się kończą; w testowym katalogu logów `last-analysis.jsonl` opisuje wynik/terminację. Po anulowaniu da się rozpocząć kolejną operację.
- [ ] **ANA-13 — Zmiana zawartości pliku.** Na kopii zmień rzeczywistą zawartość audio poza programem, odśwież folder i analizuj. Oczekiwane: stara analiza innej sygnatury nie jest traktowana jako aktualna. Nie wymagaj zachowania tożsamości przy każdej metodzie zastąpienia pliku przez zewnętrzny edytor.
- [ ] **ANA-14 — Zakres i zapis tonacji.** J lub Shift+J. Sprawdź błędne granice, Cancel, poprawny zakres i zmianę Camelot na zapis klasyczny. Po Don’t ask again włącz pytanie ponownie w Preferences → BPM and key. Sprawdź podwojenie lub zmniejszenie o połowę automatycznie wykrytego tempa bez naruszania tagów i ręcznych korekt.

## 14. Eksport audio, wznawianie i zastępowanie kopii

- [ ] **EXP-01 — Plan bez wykonania.** Zaznacz lokalne pliki i wybierz eksport z menu wierszy. Wybierz odtwarzacze w `Decks`, testowy folder docelowy i tryb `Copy`. W `Review export` sprawdź profil, operacje i ścieżki. Po anulowaniu pliki źródłowe i docelowe mają pozostać bez zmian.
- [ ] **EXP-02 — Kopiowanie do nowego folderu.** Powtórz EXP-01 i zatwierdź. Oczekiwane: kompletny odtwarzalny zestaw w nowym unikalnym folderze, także dla pozycji niewymagających konwersji; źródła nadal istnieją.
- [ ] **EXP-03 — Profil dla odtwarzaczy.** Porównaj plan dla starszego odtwarzacza bez FLAC i plan dla odtwarzacza obsługującego FLAC. Sprawdź dobrany format docelowy i zgodność z wybranymi modelami. Odsłuchaj plik po wymaganej konwersji.
- [ ] **EXP-04 — Limity jakości.** Porównaj parametry profilu w `Review export` z wynikiem na odpowiednich źródłach. Sprawdź częstotliwość i głębię bitową za pomocą ffprobe lub właściwości pliku. Eksport ma zachować niższą częstotliwość, jeśli plik mieści się w regułach odtwarzacza.
- [ ] **EXP-05 — Kopia zgodnego pliku.** Do planu dodaj zgodny MP3, AAC lub plik bezstratny obsługiwany przez wybrane odtwarzacze. Sprawdź operację Copy i porównaj sumę kontrolną wejścia z kopią.
- [ ] **EXP-06 — Zakres zaznaczenia.** Wybierz kilka plików i otwórz eksport z menu wierszy. Oczekiwane są tylko wybrane pliki. Następnie z menu playlisty w panelu otwórz eksport i sprawdź, że plan obejmuje aktywne pliki lokalne tej playlisty bez Skip.
- [ ] **EXP-07 — Filtr a eksport z menu playlisty.** Otwórz lokalną playlistę i ukryj część plików filtrem. Z menu wierszy sprawdź zakres zaznaczenia, a z menu playlisty sprawdź jej aktywne pliki lokalne bez Skip. Porównaj ścieżki w obu planach.
- [ ] **EXP-08 — Nazwy i kolizje.** Powtórz eksport do tego samego bazowego celu; użyj nazw ze spacjami i Unicode. Oczekiwane: nowy bezkolizyjny zestaw, brak nadpisania obcych plików.
- [ ] **EXP-09 — Nieobsługiwane/uszkodzone wejście.** Dołącz BAD lub plik o parametrach spoza obsługi. Oczekiwane: jawna odmowa/wyjątek w planie lub wyniku; brak przedstawienia uszkodzonego wyjścia jako zweryfikowanego sukcesu.
- [ ] **EXP-10 — Anuluj i wznów kopię.** Zacznij większy eksport Copy, anuluj po części wyników i wybierz `Library → Resume interrupted export…`. Potwierdź wznowienie do pierwotnego folderu eksportu. Po zakończeniu porównaj sumy kontrolne wcześniej zapisanych kopii. Raport `dj-digger-report.json` ma uwzględniać także ukończone pliki z poprzedniego przebiegu.
- [ ] **EXP-11 — Wznowienie po restarcie.** Powtórz przerwanie Copy, zamknij aplikację, otwórz ten sam profil i wybierz `Library → Resume interrupted export…`. Oczekiwane: wznowienie nadal dostępne. Przy braku niedokończonego eksportu komunikat `No unfinished folder exports`.
- [ ] **EXP-12 — Ostrzeżenie zastępowania.** Wyłącznie DESTROY: wybierz Replace originals. Oczekiwane: plan z ostrzeżeniem i przyciskiem Replace; Cancel nie upoważnia do zastąpienia. Kolejne nowe okno eksportu wraca do Copy.
- [ ] **EXP-13 — Faktyczne zastąpienie kopii.** Na jednym pliku DESTROY wymagającym konwersji zatwierdź Replace. Oczekiwane: Replace nie wymaga folderu docelowego; zweryfikowany wynik, zgodny lokalny rekord/playlisty i brak trwałej kopii zapasowej po sukcesie. Oryginał tej testowej kopii może zostać trwale usunięty.
- [ ] **EXP-14 — Ochrona odtwarzanego pliku.** Włącz plik DESTROY, spróbuj jego zastąpienia. Oczekiwane: odmowa dla załadowanego/przygotowanego audio; po Stop i ponownym wyborze operacja może być wykonana.
- [ ] **EXP-15 — Zmiana pliku po planie.** Wyświetl Review export, zmień kopię źródła w menedżerze/edytorze, zatwierdź. Oczekiwane: wykrycie nieaktualnego źródła, bez ślepego wykonania starego planu; czerwony baner podaje nazwę pliku i przyczynę.
- [ ] **EXP-16 — Metadane i odsłuch.** Porównaj długość, kanały, głośność, początek/koniec, tagi oraz okładkę tam, gdzie format ją obsługuje. Oczekiwane: brak niezamierzonej normalizacji/downmixu; pominięte metadane nie są obiecywane jako zachowane. Nie uznawaj wyboru profilu za dowód działania na fizycznym CDJ.
- [ ] **EXP-17 — Podsumowanie.** Ctrl+E. Porównaj liczby kopii, konwersji według formatu, pominięć i problemów z Show details. Sprawdź odtwarzacze i ostrzeżenia, osobne potwierdzenie Replace originals, pomijanie Skip i po kopiowaniu Open folder. Przy przerwaniu sprawdź Resume, jeśli dostępne.

## 15. Trwałe usuwanie plików — tylko DESTROY

- [ ] **DELETE-01 — Lista i Cancel.** W lokalnym widoku zaznacz kopie → Delete files. Oczekiwane: pełne ścieżki i jawne potwierdzenie trwałego usunięcia. Cancel/Esc pozostawia pliki.
- [ ] **DELETE-02 — Usuń jedną kopię.** Potwierdź. Oczekiwane: konkretny plik znika z dysku, folder po odświeżeniu jest spójny; dane innych plików są nietknięte. To nie jest przeniesienie do kosza systemowego.
- [ ] **DELETE-03 — Odtwarzany/przygotowany plik.** Spróbuj skasować aktualnie załadowany plik i — jeśli jest już przygotowany — następny. Oczekiwane: odmowa z prośbą o zamknięcie odtwarzacza. Po Stop wybierz plik ponownie.
- [ ] **DELETE-04 — Zmieniony plik i symlink.** Na kopiach sprawdź zmianę pliku po otwarciu potwierdzenia oraz wybranie dowiązania symbolicznego. Oczekiwane: symlink obok oryginału nie tworzy osobnego wiersza; zaznaczony symlink odrzucony przed potwierdzeniem; zmiana któregokolwiek pliku po potwierdzeniu zatrzymuje całą operację, nic nie zostaje usunięte.
- [ ] **DELETE-05 — Grupa i referencje.** Usuń kilka kopii występujących w lokalnej playliście, odśwież/otwórz ją ponownie. Oczekiwane: brak udawania dostępnego audio; zachowanie odniesień i ręcznych metadanych nie oznacza, że usunięty plik nadal istnieje.

## 16. Eksport linków i import JSON

- [ ] **DATA-01 — JSON wybranych.** Zaznacz część P1 i wybierz `Tracks → Export links… → Selected tracks (N)…` lub Shift+E. Wybierz JSON i nową ścieżkę. Sprawdź, że plik zawiera linki zaznaczonych utworów pogrupowane według kategorii.
- [ ] **DATA-02 — Cały widoczny zestaw.** Ustaw filtr i wybierz `Tracks → Export links… → All visible tracks (N)…`. Eksport ma objąć widoczne utwory niezależnie od zaznaczenia. Jeden utwór może dać kilka rekordów linków.
- [ ] **DATA-03 — CSV.** Sprawdź UTF-8, cytowanie i kolejność pól `category,artist,title,track_url,shop_link,bpm,key,release_year,label,track_id,provider,provider_track_id,link_text`.
- [ ] **DATA-04 — Nadpisanie pliku.** Eksportuj pod istniejącą testową nazwą; najpierw anuluj potwierdzenie Replace, potem je zatwierdź. Oczekiwane: anulowanie zachowuje stary plik, zatwierdzenie zapisuje nowy.
- [ ] **DATA-05 — Import JSON.** `Library → Import saved summary…` → JSON z DATA-01. Oczekiwane: tabela zgrupowana według utworów i dostępne linki. W GUI jest to widok wczytanego pliku; nie oczekuj automatycznego zapisania nowej playlisty w panelu ani odtworzenia tego widoku po restarcie.
- [ ] **DATA-06 — CSV i YAML na wejściu.** Otwórz CSV z DATA-03 przez Import saved summary… i przez przeciągnięcie pliku. Porównaj tymczasowy widok z JSON. Sprawdź też starsze nagłówki z pierwszymi 5 i 9 polami. YAML pozostaje nieobsługiwany.
- [ ] **DATA-07 — Błędny JSON.** Na kopii eksportu sprawdź ucięty JSON, brak `track_url`, kategorię niebędącą listą, nieistniejącą ścieżkę. Oczekiwane: czytelny błąd bez utraty biblioteki; poprawny plik nadal można zaimportować.
- [ ] **DATA-08 — Niedozwolony schemat URL.** W kopii JSON zmień jeden `shop_link` na `javascript:alert(1)` lub `file:///tmp/test`. Oczekiwane: odrzucenie przy imporcie, bez wykonania czy otwarcia tego adresu.
- [ ] **DATA-09 — Pliki usług.** Wyłącz wyszukiwanie po imporcie. Shift+A, osobno Spotify, TIDAL, YouTube i YouTube Music. Sprawdź ikonę i nazwę źródła, kolejność i powtórzenia. Tylko YouTube czyta linki produktów z Description. Spotify i TIDAL po podaniu linku kierują do CSV. Bez własnego pliku brak odsłuchu z tych usług.
- [ ] **DATA-10 — Aktualizacja i odzyskiwanie.** W Import into wybierz istniejącą listę tej samej usługi. Sprawdź nową kolejność i zachowane decyzje, pliki, usunięcia i nazwę. Błędny plik nie zmienia listy. Po usunięciu testowej listy ze Skip wczytaj ten sam CSV. Porównaj domyślną nową listę z jawnym przywróceniem oznaczeń po sprawdzeniu pozycji.
- [ ] **DATA-11 — YouTube przez link, opcjonalny odczyt.** Przy skonfigurowanym kliencie sprawdź anulowanie zgody. Za zgodą właściciela porównaj linki YouTube i Music do publicznej lub niepublicznej playlisty. Sprawdź brak wyszukiwania w sklepach i eksportu podsumowań. Po rozłączeniu znikają tytuły i kanały z API, zostają decyzje i powiązania. Po ponownym połączeniu odśwież listę.

## 17. Bandcamp, Beatport i Soundiiz — zatrzymanie przed zakupem

- [ ] **FIND-01 — Samo wyszukiwanie.** Sprawdź Ask each time, Always i Never w Preferences → Carts and stores. Not now pomija wyszukiwanie. Find in stores → Search automatically uruchamia je ręcznie. Sprawdź postęp, Cancel i Resume. Blokada sklepu pozostawia wynik niezweryfikowany.
- [ ] **FIND-02 — Wybór.** W Review… porównaj wersję, wykonawcę, czas i ISRC. Sprawdź This one, None of these, Not this track oraz Store results… po restarcie. Odrzucenie i brak dopasowania są pamiętane 30 dni. Search again pozwala szukać wcześniej. Forget result przywraca własne linki utworu. Koszyki pozostają bez zmian.

### Opcjonalne próby po osobnej zgodzie na zapis

Przed testem zapisz obecny stan koszyka. Bez zgody użyj atrap lub pomiń poniższe próby.

- [ ] **SHOP-01 — Połączenie przeglądarki.** Wyłącz rozszerzenie w przeglądarce i wybierz „Dodaj do koszyka” na pozycji Bandcamp. Oczekiwane: raport z „nierozpoczęte” i przyciskiem „Połącz przeglądarkę i spróbuj ponownie”; po jego użyciu dialog `Connect browser` (status „Not connected…", kroki dla Chrome/Edge/Brave i Firefoksa, folder rozszerzenia z przyciskiem `Copy path`); po włączeniu rozszerzenia `Check connection` wznawia ten sam koszyk. Cancel w dialogu kończy się neutralnym „Cancelled", nie czerwonym błędem. Nie ma już `Store accounts…` ani logowania Bandcamp w aplikacji: koszyk używa sesji z Twojej przeglądarki, a koszyk gościa też działa. Bez samoczynnego zakupu; nie wymagaj logowania ani koszyka Beatport.
- [ ] **SHOP-02 — Pojedynczy Bandcamp.** Zaznacz jeden SHOP o stałej cenie, „Dodaj do koszyka”. Oczekiwane: bez pytania o akceptację, bez nowego okna; „Pokaż koszyki” w raporcie otwiera kartę koszyka; poprawny produkt i zweryfikowany wynik dodania albo wyraźna odmowa. Sprawdź dokładny utwór/wydanie w koszyku, **zatrzymaj się przed Checkout**.
- [ ] **SHOP-03 — Już w koszyku.** Wybierz produkt, którego obecność w koszyku została potwierdzona, i użyj „Dodaj do koszyka”. Sprawdź rozpoznanie istniejącej pozycji, bez niekontrolowanych ponownych dodawań i bez uznawania produktu za pobrane audio.
- [ ] **SHOP-04 — Grupa z brakami.** Zaznacz kilka produktów i jeden utwór bez linku do sklepu → „Dodaj do koszyka”. Oczekiwane: raport liczy dodane i nieudane, a utwór bez linku jest wyszukany w sklepach (chyba że w ustawieniach jest „Nigdy”); „Otwórz stronę” otwiera jego stronę; sprawdź rzeczywisty koszyk, bez płatności.
- [ ] **SHOP-05 — Anulowanie na etapie preflight.** Cancel zaraz po „Dodaj do koszyka” na grupie. Oczekiwane: żadne dodanie po anulowaniu; karty robocze znikają z Twojego okna, Twoje karty zostają.
- [ ] **SHOP-06 — Cena elastyczna.** Wybierz produkt name-your-price. Oczekiwane: w koszyku po cenie minimalnej; po zmianie w Settings „Bandcamp name-your-price items go into the cart at” na sugerowaną — po cenie sugerowanej przez artystę (gdy wyższa). Nie realizuj nawet zamówienia za 0.
- [ ] **SHOP-07 — Właściwy produkt.** Użyj linku do albumu/wydania z kilkoma wersjami utworu. Oczekiwane: brak samowolnego dodania niepewnego remiksu lub całego wydania jako pewnego pojedynczego utworu; przypadek niejednoznaczny powinien zostać wyjaśniony.
- [ ] **SHOP-08 — Zmiana ceny/niedostępność.** Jeśli trafisz na produkt niedostępny lub zmieniony od preflight, sprawdź wynik. Oczekiwane: zatrzymanie/odmowa zamiast cichej akceptacji nowej tożsamości lub ceny. Bez kontrolowanego przypadku oznacz NIE TESTOWANO.
- [ ] **SHOP-09 — Niepotwierdzone dodanie.** Gdy raport pokazuje utwór w „Niepotwierdzone”, najpierw sprawdź koszyk. „Ponów niepotwierdzone” ma znów odczytać koszyk przed dodaniem i nie dodać produktu drugi raz.
- [ ] **SHOP-10 — Ponowienie bezpiecznych awarii.** Użyj „Spróbuj ponownie” w raporcie po usunięciu przyczyny. Oczekiwane: ruszają tylko utwory, dla których na pewno nic nie wysłano.
- [ ] **SHOP-11 — Anulowanie podczas grupy.** Cancel po rozpoczęciu pracy. Oczekiwane: kliknięte już dodanie może dokończyć sprawdzanie; wynik nie obiecuje cofnięcia koszyka. Porównaj faktyczny koszyk, potem usuń testowe pozycje.
- [ ] **SHOP-12 — Filtr sklepu.** Zaznacz w „Sklepy” tylko Beatport. Oczekiwane: przycisk nazywa się „Dodaj do koszyka”, a utwór z linkami do obu sklepów trafia wyłącznie do koszyka Beatport. Z filtrem Gate lub SoundCloud przycisk nazywa się „Pobierz” i nic nie trafia do koszyka.
- [ ] **SHOP-13 — Dokładny Beatport track.** „Dodaj do koszyka” na wybranym produkcie z ID może dodać go do koszyka zalogowanego konta. Sprawdź zgodność produktu, ceny i wyniku z zawartością koszyka. Brak potwierdzenia nie oznacza sukcesu.
- [ ] **SHOP-14 — Beatport release/fallback.** Powtórz z linkiem wydania. Oczekiwane: dokładne dopasowanie, jeśli uda się je potwierdzić, albo wpis oparty na oczyszczonych artist/title przy blokadzie dostawcy; brak wymyślonego exact track URL.
- [ ] **SHOP-15 — Podgląd wyników i koszyka.** W raporcie wybierz „Pokaż koszyki”, potem „Zamknij”. Oczekiwane: właściwe okno i powrót do GUI; brak okna nie może wymazać wcześniejszych zweryfikowanych dodań.
- [ ] **SHOP-16 — Jawne wysłanie do Soundiiz.** Dla gotowych pozycji Beatport kliknij przycisk `Send playlist to Soundiiz`. Oczekiwane: nowy lokalny plik tekstowy; przy udanej odpowiedzi metadane/URL-e w schowku i strona podglądu Soundiiz. Porównaj wykonawcę, remiks i tytuł; **zatrzymaj się na przeglądzie**, bez płatnego planu/zakupu.
- [ ] **SHOP-17 — Powtórny zapis i błąd handoffu.** Powtórz generowanie playlisty; osobno sprawdź próbę przy niedostępnej sieci. Oczekiwane: bez nadpisania poprzedniego pliku; przy błędzie Soundiiz lokalny plik nadal istnieje. Schowek i przeglądarka mogą nie zostać zaktualizowane po nieudanym żądaniu.
- [ ] **SHOP-18 — Limit Soundiiz.** Jeżeli dysponujesz ponad 200 gotowymi pozycjami, sprawdź odmowę/ograniczenie handoffu. Oczekiwane: osobny komunikat o limicie 200 utworów (bez żądania do Soundiiz), a nie ogólne „Soundiiz import failed”; zachowany lokalny plik. Bez takiego zestawu NIE TESTOWANO.
- [ ] **SHOP-19 — Porządek po teście.** Usuń z koszyka testowe dodatki, sprawdź zachowanie wcześniejszych pozycji. Oczekiwane: żadnego zamówienia, obciążenia, zakupu subskrypcji ani niezamierzonego transferu.
- [ ] **ACQ-01 — Pobierz / dodaj do koszyka, atrapy.** Przygotuj pobranie, produkt, Owned, Skip i brak drogi. Sprawdź jednokrotne rozliczenie każdej pozycji i liczniki, dla „Najpierw za darmo” i „Najpierw kup”. Druga droga rusza tylko po pewnym „nie ma”, „nie sprzedaje” lub odmowie.
- [ ] **ACQ-02 — Utracona odpowiedź, atrapy.** Po możliwym wysłaniu żądania sprawdź „Niepotwierdzone”, następnie blokadę także po restarcie i dla wspólnej bramki lub produktu. „Spróbuj ponownie” może sprawdzić koszyk bez ponawiania dodania.
- [ ] **ACQ-03 — Zgoda na bramki, atrapy.** Przy pustym `gates_agreed` uruchom pobieranie z bramką, także z wypełnionym imieniem i e-mailem. Oczekiwane: jedno pytanie przed pierwszą bramką; „Nie teraz” nie otwiera żadnej bramki, a reszta się wykonuje; po zgodzie pytanie nie wraca.
- [ ] **ACQ-04 — Zatrzymanie i zerwana przeglądarka, atrapy.** Zatrzymaj długą serię w połowie, potem powtórz z rozłączonym rozszerzeniem. Oczekiwane: reszta jako „nierozpoczęte” i raport w obu przypadkach.
- [ ] **UNSHARE-01 — Odmowa i niepewny wynik.** Na atrapach sprawdź odmowę przy niepełnej liście i zmianie konta. Po utracie odpowiedzi na DELETE aplikacja ma zgłosić niepewny wynik i nie ponawiać żądania.
- [ ] **UNSHARE-02 — Przegląd na atrapach.** Zaznacz publiczne utwory SoundCloud i wybierz z menu kontekstowego lub przez More actions opcję `More → Undo reposts…`. Sprawdź konto, identyfikator i pełne linki. Zostaw jeden zaznaczony repost. Przytrzymaj Enter na Continue with 1 repost. Sprawdź, że potwierdzenie pokazuje tylko ten utwór i po zwolnieniu klawisza nadal nie wysłano DELETE. Wybierz Back, sprawdź zachowanie zaznaczenia i anuluj przez Keep reposts. Konto pozostaje bez zmian.
- [ ] **UNSHARE-03 — Po pobieraniu na atrapach.** W Preferences → Carts and stores → Undo reposts after downloads sprawdź domyślne Ask after the downloads i tryb Always. Wcześniejsze reposty pozostają poza listą. Żadna obecna bramka nie potwierdza autorstwa repostu, więc wszystkie nowe pozycje wymagają zaznaczenia i potwierdzenia. Przy Never sprawdź, czy aplikacja pomija oba odczyty i nadal pozwala na ręczny przegląd.
- [ ] **UNSHARE-04 — Otwieranie stron na atrapach.** Zasymuluj brak sesji i przechwyć otwieranie adresów. W Open tracks on SoundCloud? przy pięciu linkach wszystkie są zaznaczone, przy sześciu żaden. Not now zamyka okno. Po wyborze jednego linku Open 1 track otwiera wyłącznie tę stronę. Aplikacja nie cofa repostu.
- [ ] **UNSHARE-05 — Wyłącznie właściciel po instalacji.** Pierwszą rzeczywistą próbę wykonuje właściciel na jednym świadomie wybranym publicznym utworze, który już udostępnił. Po pełnym odczycie repostów i sprawdzeniu konta oraz linku w obu krokach może wybrać Undo 1 repost. Sprawdza wynik bezpośrednio w SoundCloud. Przy niepewnym wyniku kończy próbę bez ponawiania.

## 18. Błędy, operacje w tle, diagnostyka i zamykanie

- [ ] **ERR-01 — Baner błędu.** Otwórz nieprawidłowy JSON lub niedostępny folder. Oczekiwane: widoczny baner z Details i Dismiss error; można dalej obsługiwać aplikację.
- [ ] **ERR-02 — Trwałość komunikatu.** Po błędzie wykonaj akcję informacyjną. Oczekiwane: nowa informacja nie usuwa błędu; Dismiss ukrywa baner, ale wpis pozostaje w Help → Messages.
- [ ] **ERR-03 — Diagnostyka.** Help → Diagnostics. Oczekiwane: ścieżka i czytelny końcowy fragment logu do skopiowania; brak niezamierzonego wysyłania logów. Messages to ograniczona historia bieżącego okna, nie pełny dziennik wszystkich sesji.
- [ ] **ERR-04 — Dane w logach.** Po logowaniu i bramkach przejrzyj własny log, szukając przypadkowo ujawnionych tokenów, cookies lub danych dostępu. Oczekiwane: dane uwierzytelniające zredagowane. Do zgłoszenia błędu dołączaj tylko przejrzany fragment.
- [ ] **ERR-05 — Błąd a blokada dostawcy.** Zapisz URL typu źródła, etap i komunikat przy 403/CAPTCHA/timeout. Oczekiwane: da się ustalić, co nie doszło do skutku; nie oznaczaj testu PASS tylko dlatego, że pojawił się komunikat.
- [ ] **ERR-06 — Druga operacja.** Podczas analizy/downloadu spróbuj drugiej głównej operacji. Oczekiwane: kontrolowane wyłączenie/odmowa lub uporządkowanie pracy; żadnego niekontrolowanego nakładania dwóch takich zadań. Zwykła nawigacja i transport mają pozostać używalne.
- [ ] **ERR-07 — Zamknięcie podczas pracy.** Osobno zamknij aplikację podczas pobierania, analizy i eksportu Copy. Oczekiwane: kończy/anuluje własne zadania, nie pozostawia nieskończonego procesu; po ponownym starcie kompletne wyniki są zachowane, niedokończone nie udają sukcesu.
- [ ] **ERR-08 — Zamknięcie z pytaniem.** Zamknij aplikację przy otwartym potwierdzeniu lub formularzu. Oczekiwane: nie zatwierdza automatycznie operacji i daje się ponownie uruchomić.
- [ ] **ERR-09 — Utrata sieci.** Odłącz sieć, otwórz zapisaną playlistę i lokalny folder, odtwórz lokalny plik; następnie wykonaj akcję wymagającą sieci. Oczekiwane: lokalne operacje działają, sieciowa kończy się wyjaśnionym błędem; po przywróceniu sieci można ponowić.
- [ ] **ERR-10 — Dłuższa sesja.** Przez 30–60 min przełączaj playlisty/foldery, odtwarzaj, filtruj i pobieraj. Oczekiwane: brak narastającego opóźnienia, lawiny okien/procesów i utraty reakcji. Zapisz użycie RAM na początku i końcu; nie stosuj wymyślonego twardego limitu wydajności.
- [ ] **ERR-11 — Jedna instancja.** Przy otwartym GUI uruchom drugie `dj-digger-gui` i w terminalu dowolne `dj-digger` (np. `dj-digger auth status`). Oczekiwane: drugie GUI kończy się komunikatem „Another dj-digger instance is using this data directory"; polecenie CLI kończy się tym samym komunikatem i kodem 2; pierwsze GUI działa dalej. Po zamknięciu GUI polecenie CLI działa. Przy dwóch profilach z różnym `XDG_DATA_HOME` blokada instancji nie zadziała, ale drugie dj-digger nie przejmie gniazda rozszerzenia: logowanie SoundCloud w CLI pokaże „another dj-digger is already connected to the browser extension” i przejdzie na ukryty monit o token, a pierwsze GUI nadal steruje przeglądarką.

## 19. Dodatkowa akceptacja platformy i granice ręcznych prób

- [ ] **PLAT-01 — Skalowanie.** Powtórz najważniejsze menu, formularze i transport przy systemowym skalowaniu 100%, 150%, 200%, jeśli dostępne. Oczekiwane: czytelny interfejs i dostępne przyciski.
- [ ] **PLAT-02 — Klawiatura i dostępność.** Spróbuj dojść Tab/Shift+Tab do pól i przycisków oraz odczytać podstawowe kontrolki czytnikiem ekranu, jeśli go używasz. Oczekiwane do oceny: widoczny fokus i zrozumiałe nazwy. Pełna dostępność nie jest potwierdzona samymi testami startu.
- [ ] **PLAT-03 — Uruchomienie bez terminala.** Po testach izolowanych sprawdź sam start z menu aplikacji, nie wykonując tam destrukcyjnych prób. Oczekiwane: GUI i ikona działają; pamiętaj, że ten skrót używa normalnego profilu.
- [ ] **PLAT-04 — Inny system, jeśli masz sprzęt.** Na Windows/macOS powtórz start, pliki ze spacjami, audio, analizę, przeglądarkę i Copy. Oczekiwane: kompletna ścieżka na tym konkretnym systemie; test na Linuksie nie zalicza Windows ani macOS.
- [ ] **PLAT-05 — Instalacja/aktualizacja na testowym profilu.** Jeżeli osobno testujesz instalator, sprawdź aktualizację, skróty i zachowanie biblioteki po ponownym uruchomieniu. Oczekiwane: zachowane dane; wykonanie samych testów GUI nie potwierdza instalatora ani podpisu wydawcy.
- [ ] **PLAT-06 — Instalator Windows w środowisku testowym.** Porównaj pierwszą instalację i aktualizację. Sprawdź zachowanie języka, folderu i wyboru skrótu bez powtarzania pytań. Rozwiń Show more, porównaj pięć etapów i dziennik. Procenty dotyczą kopiowania.

Awaria w dokładnym momencie zapisu bazy, podmiana ceny pomiędzy odczytem a kliknięciem, uszkodzenie dziennika eksportu, power loss i wyścigi dwóch procesów wymagają kontrolowanego środowiska/atrap. Nie wywołuj ich na własnej bibliotece. Jeśli nie da się bezpiecznie przygotować przypadku, zostaw NIE TESTOWANO. Przy planowym teście odzyskiwania po wymuszonym przerwaniu użyj osobnego profilu, kopii DESTROY i zachowaj stan przed/po do analizy; nie utożsamiaj go z gwarancją odporności na awarię nośnika.

## 20. Pełne przebiegi od początku do końca

Poniższe przebiegi spinają pojedyncze przypadki. Zaliczenie osobnych przycisków nie zastępuje tych sekwencji.

- [ ] **E2E-01 — Publiczne kopanie → lokalny plik.** Czysty profil → preferencje → dodaj P1 → filtruj → odsłuchaj → oznacz/undo → wybierz darmowy download → sprawdź plik → otwórz folder → odtwórz lokalnie → restart → sprawdź status i dostępność.
- [ ] **E2E-02 — Własne konto → prywatna playlista.** Logowanie → import OWN z private → porównanie zawartości → status wspólnego utworu → restart → wylogowanie → kontrolowana odmowa prywatnej akcji → ponowne publiczne użycie.
- [ ] **E2E-03 — Lokalny set.** Dodaj L1 → przejrzyj pliki → analiza → ręczna poprawka → zapisz lokalną playlistę → odsłuch kolejnych utworów → eksport Copy z Review → sprawdź pliki/parametry → ponownie otwórz wynik w GUI → restart.
- [ ] **E2E-04 — Bramka z człowiekiem.** Dodaj źródło GATE → D → wymagany profil/logowanie/ręczny krok → ukończ darmowy download → wróć do GUI → sprawdź got, ścieżkę i odsłuch → restart. Drugi przebieg zakończ Cancel i porównaj różnicę.
- [ ] **E2E-05 — Sklepy bez zamówienia.** Playlista z SHOP → sprawdź produkt i cenę → „Dodaj do koszyka” → sprawdź koszyk Bandcamp → sprawdź zawartość → osobne pozycje Beatport → jawny handoff Soundiiz → porównaj plik i podgląd → zakończ przed zakupem/transferem → usuń testowe dodatki z koszyka.
- [ ] **E2E-06 — Odporność na przerwanie.** Zaznacz dużą partię lokalnych plików → eksport Copy → Cancel po części wyników → zamknij i uruchom ponownie → `Library → Resume interrupted export…` → sprawdź kompletność → odtwórz wynik → przejrzyj diagnostykę.
- [ ] **E2E-07 — Biblioteka i wymiana linków.** Dodaj P1/P2 → statusy → eksport wybranego zestawu do JSON/CSV → import JSON i CSV → porównanie → usunięcie testowego wiersza z zapisanej playlisty → refresh → restore → restart → kontrola trwałości.

## 21. Rozszerzenie przeglądarki (W1–W23)

Korzystaj wyłącznie z profili testowych. Zapisuj wyniki osobno dla każdego systemu i przeglądarki. Próby wymagające dostępu do konta lub jego zmiany podlegają zasadom z początku dokumentu.

- [ ] **W1 — Pierwsze uruchomienie bez rozszerzenia.** Uruchom GUI i wybierz `Settings → Preferences… → Accounts → Connect browser…`. Sprawdź, czy `Open Chrome Web Store` otwiera stronę rozszerzenia i przywraca dialog. W Chrome, Edge i Brave użyj sklepu. Edge pyta o zgodę na rozszerzenia z innych sklepów. Rozwiń `Developer install` i sprawdź instrukcję Load unpacked. W Firefoksie użyj `about:debugging` → Load Temporary Add-on i wskaż ZIP dla Firefoksa bez uprawnienia `offscreen`. Sprawdź odpowiedź `hello` w ciągu 3 s po `Check connection` oraz nazwę przeglądarki, wersję i stan dostępu w wierszu `Browser` w Accounts.
- [ ] **W2 — Logowanie SoundCloud przy zalogowanej przeglądarce.** Zaloguj się na soundcloud.com w przeglądarce z rozszerzeniem, wyloguj dj-digger (`Sign out…`), potem `Sign in…`. Sprawdź, czy token został zapisany bez okna logowania.
- [ ] **W3 — Logowanie SoundCloud przy wylogowanej przeglądarce.** Wyloguj się z soundcloud.com w przeglądarce i powtórz. Oczekiwane: karta `/signin` w oknie roboczym; po zalogowaniu token zapisany i okno robocze zamknięte.
- [ ] **W4 — Partia 5 bramek Hypeddit (e-mail, click-through, komentarz).** Użyj własnego e-maila w Settings. Oczekiwane: **żadne okno, karta ani popup przeglądarki w trakcie**; w aplikacji pasek postępu każdego wiersza (pół paska = w przeglądarce, pełny = plik jest); wszystkie pliki pobrane, każdy pod właściwym utworem; pliki w folderze playlisty; brak kopii w folderze Pobrane przeglądarki.
- [ ] **W5 — Bramka z CAPTCHA i z pierwszą zgodą Spotify (Agree klika człowiek).** Oczekiwane: **przed jakimkolwiek oknem** jedno pytanie „Niektóre bramki czekają na Ciebie” na końcu serii; „Nie teraz” → wiersze w raporcie, okno się nie pojawia; „Otwórz bramki” → okno robocze pokazuje tylko odroczone karty (bez duplikatów, karty rozstrzygniętych bramek zamknięte); po akcji człowieka plik pobrany. Sprawdź też pobranie, które przeglądarka wstrzymuje (pytanie „gdzie zapisać” lub ostrzeżenie o niebezpiecznym pliku): nigdy nie jest przyjmowane samo, w ukrytym przebiegu wiersz trafia do okna, w oknie kończy się błędem „nothing was kept”.
- [ ] **W6 — Koszyk Bandcamp: 3 pozycje, w tym jedna name-your-price.** Oczekiwane: bez okna i bez pytania o akceptację; karty robocze nieaktywne w Twoim oknie (Twoja aktywna karta zostaje aktywna); na końcu aktywna karta koszyka z 3 pozycjami, NYP po cenie minimalnej; nic nie kliknięte poza add-to-cart. Karta koszyka jest już Twoja: przejście do checkoutu z niej działa (nie klikaj go). **Zatrzymaj się przed Checkout.**
- [ ] **W7 — Koszyk Beatport: 3 pozycje z ID + 1 bez ID + 1 utwór bez linku do sklepu.** Oczekiwane: jak W6; 3 w koszyku Beatport; raport wymienia 2 niedodane z powodem; „Otwórz stronę” otwiera stronę każdego; Soundiiz zostaje jako opcja.
- [ ] **W8 — Zamknięcie aplikacji w trakcie / zamknięcie przeglądarki w trakcie / przeładowanie rozszerzenia w trakcie** (partia gate'ów lub koszyka, osobno). Oczekiwane: brak zawieszenia; wiersze z jasnym błędem („browser extension restarted” lub rozłączenie); proces `dj-digger-host` kończy się po zamknięciu przeglądarki; po testach brak osieroconych procesów `dj-digger-host` (`pgrep -a dj-digger-host`).
- [ ] **W9 — Anulowanie partii gate'ów i koszyka (także w trakcie etapu weryfikacji).** Oczekiwane: jak w GATE-08 i SHOP-11; brak nakładających się poleceń na karcie.
- [ ] **W10 — Instalacja z wheela na czystym systemie bez Chromium.** Oczekiwane: brak pobierania przeglądarki; brak `playwright` w zależnościach pakietu (`pip show dj-sc-digger` / `uv.lock`); w pakiecie jest skrypt `dj-digger-host` i folder `webext/extension`.
- [ ] **W11 — `selftest.html` w Chrome i Firefoksie.** Wczytaj niezapakowane rozszerzenie ze źródeł `dj_digger/webext/extension`, ponieważ paczki do sklepów pomijają pliki testu. W Chrome otwórz `chrome-extension://<ID z chrome://extensions>/selftest.html`, a w Firefoksie `moz-extension://<Internal UUID z about:debugging>/selftest.html`. Każda linia wyniku ma kończyć się PASS.
- [ ] **W12 — Dwie przeglądarki z rozszerzeniem jednocześnie.** Sprawdź, czy partia zostaje w przeglądarce, w której się zaczęła (nowa sesja wybiera ostatnio aktywną). Jej nazwę sprawdź w `Preferences… → Accounts`.
- [ ] **W13 — Odebranie uprawnień do hostów w Firefoksie (`about:addons`).** Sprawdź, czy `Browser` w Accounts pokazuje „missing site access”. Polecenia dają czytelny błąd zamiast zawieszenia. `welcome.html` pozwala przywrócić dostęp (`Grant site access`).
- [ ] **W15 — Wyniki pobierania.** Partia bramek z nieudanymi wierszami (np. usunięta bramka, rozszerzenie wyłączone). Oczekiwane: raport z powodami; „Spróbuj ponownie” rusza tylko z tymi, dla których na pewno nic nie wysłano; „Otwórz stronę” otwiera bramkę; przy braku rozszerzenia „Połącz przeglądarkę i spróbuj ponownie”.
- [ ] **W14 — `dj-digger browser unregister` (albo `Disconnect…`).** Przy zamkniętym GUI w terminalu. Sprawdź, czy manifesty hosta (i wpisy rejestru na Windows) zostały usunięte. Rozszerzenie pokazuje „not connected”. Przy `Disconnect…` w GUI rejestracja wraca przy następnym starcie aplikacji.
- [ ] **W16 — Start z panelu.** Po pierwszym uruchomieniu zainstalowanego GUI zamknij aplikację. Otwórz panel rozszerzenia i kliknij **Open dj-digger**. Oczekiwane jest jedno okno aplikacji. Przycisk **Open dj-digger** ma wtedy zniknąć z panelu. Zminimalizuj okno i kliknij płytę w panelu. Okno ma się przywrócić zmaksymalizowane i przejąć fokus, jeśli menedżer okien na to pozwala. Zamknij przeglądarkę i sprawdź, że aplikacja nadal działa.
- [ ] **W17 — Import przy zamkniętej aplikacji.** Otwórz publiczną playlistę na soundcloud.com i użyj przycisku z logo w nagłówku (po najechaniu pokazuje **Import to DJ Digger**). Aplikacja ma się uruchomić i rozpocząć import tylko raz. Powtórz przez panel rozszerzenia i z menu ⋯ na kafelku playlisty, gdzie import jest ostatni. Ma go nie być na stronach pojedynczych utworów, w ich wierszach i menu More. Przy działającej aplikacji kliknij logo na profilu. Ma się otworzyć panel z playlistami i osobnym, niezaznaczonym polem polubionych utworów.
- [ ] **W17a — Znaczek „Na dysku”.** Otwórz playlistę z utworem, którego plik jest w bibliotece. Ma go oznaczać zielony znaczek. Wyłącz znaczki w Preferences → Accounts: mają zniknąć z otwartej karty od razu.
- [ ] **W18 — Daily Drops i Weekly Wave.** Zaloguj się w przeglądarce z rozszerzeniem na uzgodnione konto testowe SoundCloud. Zaimportuj każdą playlistę poleceń przyciskiem na stronie lub kafelku, a drugi raz tego samego dnia przez panel rozszerzenia. Sprawdź datę w nazwie, kolejność i liczbę utworów oraz jeden zapis na playlistę i dzień. Otwórz migawkę po restarcie i sprawdź, że menu nie oferuje odświeżania. Gdy dana playlista nie jest dostępna na koncie, odnotuj to osobno.
- [ ] **W19 — Prywatna i publiczna playlista w SoundCloud.** Użyj tego samego uzgodnionego konta testowego w aplikacji i przeglądarce. Zaznacz publiczne utwory testowe i wybierz `Add to playlist → Create playlist from selection…`. Włącz `Also create on SoundCloud`, wybierz `Private` i sprawdź konto, przeglądarkę, nazwę oraz widoczność w potwierdzeniu. Powtórz z inną nazwą i `Public`, jeśli uzgodniono publikację testową. Na stronie SoundCloud sprawdź widoczność i kolejność utworzonych playlist. Do jednej wyślij przez `Add to playlist` utwór obecny i nowy. Oczekiwane są jeden dodany, jeden już obecny i brak duplikatu w serwisie. Po próbie usuń ręcznie utworzone playlisty testowe.
- [ ] **W20 — Panel i strona powitalna.** Sprawdź stan połączenia, odnośniki, prywatność i obsługę klawiaturą. Przy zamkniętym GUI sprawdź w panelu źródło SoundCloud, pauzę, wznowienie, poprzedni i następny utwór oraz przewijanie, gdy strona na to pozwala. Na suwaku sprawdź strzałki (5 s), Page Up i Page Down (10% utworu), Home (początek) i End (sekunda przed końcem). Przy odtwarzaniu z aplikacji naciśnij szybko trzy razy strzałkę w prawo. Pozycja z dala od końca powinna przesunąć się o 15 s. Zacznij przeciągać suwak przed automatycznym przejściem do kolejnej pozycji z tym samym nagraniem. Zwolnienie suwaka po przejściu nie powinno przewinąć kolejnej pozycji.
- [ ] **W21 — Wzajemna pauza.** Sprawdź oba kierunki z kilkoma kartami. Po pauzie brak automatycznego wznowienia. Wyłącz Mutual pause w Preferences → Accounts i porównaj wynik.
- [ ] **W22 — Next i Skip track.** Podczas odsłuchu P1 przejdź do P2. Next zmienia pozycję bez oznaczania. Skip track pomija bieżący utwór w P1 i przechodzi dalej lub kończy odsłuch. Ctrl+Z przywraca status bez cofnięcia kolejki. Sprawdź brak Skip track przy sterowaniu kartą SoundCloud i folderem. W trakcie pracy porównaj postęp i możliwość anulowania w aplikacji i panelu.
- [ ] **W23 — Zmień po szybkim dodaniu.** Użyj atrapy SoundCloud z dwiema własnymi playlistami A i B oraz trzema utworami poza nimi.
  1. Ręcznie dodaj pierwszy utwór do A w panelu SoundCloud. Bez przeładowania strony kliknij dodawanie przy drugim utworze. Sprawdź, czy drugi utwór trafił do A tylko raz. W prawym górnym rogu pod powiadomieniami SoundCloud powinien pojawić się komunikat `Dodano do „A”` z przyciskiem „Zmień”.
  2. Najedź na „Zmień”. Gdy powiadomienie SoundCloud zniknie, przycisk ma pozostać pod kursorem. Kliknij bez poruszania myszą. Powinien otworzyć się panel drugiego utworu bez zmian na playlistach. Zamknij go bez wyboru. Drugi utwór ma pozostać tylko w A.
  3. Powtórz szybkie dodanie z trzecim utworem. Od razu wybierz „Zmień”, potem B. Dopiero po potwierdzeniu dodania do B może nastąpić usunięcie z A. Przy niepewnym wyniku przerwij próbę bez ponawiania.
  4. Na świeżej atrapie z drugim utworem już w A ręcznie dodaj pierwszy do A. Przy drugim wybierz dodawanie. Po komunikacie `Już jest w „A”` kliknij „Zmień” i wybierz B. Drugi utwór ma pozostać w obu playlistach bez duplikatów.
  5. Powtórz krok 1 na świeżej atrapie. Przed kliknięciem „Zmień” podmień w tym samym wierszu odnośnik drugiego utworu na odnośnik trzeciego. Rozszerzenie powinno wskazać ręczny wybór przez „Dodaj do playlisty” przy właściwym utworze. Nie może otworzyć panelu trzeciego utworu ani zmienić playlist.
  6. Powtórz krok 1. Kliknij puste miejsce na stronie, potem „Zmień”. W zwykłym panelu wybierz B. Drugi utwór powinien pozostać także w A.
  7. Po aktualizacji z 1.5.2 na atrapie sprawdź zawartość A, jeśli w starej karcie zabrakło potwierdzenia. Nie ponawiaj dodania w ciemno. Odśwież każdą kartę lub otwórz nową. Sprawdź, czy pierwsze dodanie w każdej karcie otwiera zwykły panel bez automatycznego zapisu.

Dodatkowo: `npx web-ext lint` w `dj_digger/webext/extension` bez błędów (lokalnie, przed podpisem XPI) i zielony domyślny pytest w CI na trzech systemach.

## Znane różnice, żeby nie testować funkcji, których GUI nie udostępnia

| Obszar | Co rzeczywiście wynika z kodu |
| --- | --- |
| Import CSV | Import saved summary… otwiera JSON lub CSV z linkami. Shift+A importuje playlistę z pliku usługi. |
| Cofanie usunięcia | Ctrl+Z cofa statusy i zmiany powiązań. `Restore removed tracks…` z menu playlisty przywraca jej usunięte pozycje. |
| Lokalna playlista | Może łączyć pliki i utwory SoundCloud. `Remove from playlist…` usuwa pozycję z listy. Trwałe `Delete files…` jest dostępne w widoku folderu. |
| Playlista w SoundCloud | Utworzenie przez `Also create on SoundCloud` jest jednorazowe. Zmiany lokalnej kopii są niezależne, a dopisanie w serwisie wymaga wyboru docelowej playlisty SoundCloud. |
| Importowane podsumowanie | Backend buduje tymczasowy widok. Ta akcja nie zapisuje automatycznie playlisty. |
| CDJ/rekordbox | Wybór odtwarzaczy w `Decks` wyznacza profil audio. Eksport zapisuje pliki audio do folderu. |
| Eksplorator | Pokazuje obsługiwane rozszerzenia z `media.FORMATS`; lista nie jest identyczna z szerszą listą skanera. Filtry tabeli są ograniczone do załadowanej strony. |
| Analyze folder | Obejmuje bezpośrednie pliki całego folderu, ignorując filtr, zaznaczenie i stronę. Rekursja jest opcją eksportu, nie tego polecenia analizy. |
| Sklepy i filtr | Open links i główny przycisk honorują wybrane sklepy. Filtr ma jeden wpis „Gate”; tabela nadal nazywa stronę gate’u. |
| Potwierdzenie koszyka | Od 1.4.0 brak formularza akceptacji: koszyk to nie zakup, przegląd odbywa się w karcie koszyka. |
| Wynik koszyka i pobierania | Jeden raport ma sekcje i przetłumaczone powody. Teksty ze strony sklepu lub gate’u mogą zostać w oryginale. |
| Beatport | Koszyk Beatport dla dokładnych ID przy zalogowanej przeglądarce; reszta w „nie dodano” z opcją otwarcia linków, Soundiiz jako opcja. |
| Wylogowanie | Przycisk w Accounts usuwa sesję SoundCloud z aplikacji. Sesja w przeglądarce ma osobne logowanie i wylogowanie. |
| Skróty | Korzystaj z Help → Keyboard shortcuts w GUI. Np. E oznacza edycję BPM/Key, Shift+E eksport linków, P poprzedni utwór. |
| Metadane lokalne | Eksplorator uzupełnia metadane na podstawie tagów pliku, z analizą BPM i Key zapisaną w bibliotece. Kolumna Format pokazuje rozszerzenie i bitrate po odczycie, jeśli jest dostępny. |
| Analiza i sprzęt | Dostępna funkcja analizy nie oznacza zmierzonej dokładności na kolekcji DJ-skiej; zgodność pliku nie zastępuje próby na odtwarzaczu. |
| Aktualizacje | `Help → Check for updates` sprawdza dostępność. Instalacja wymaga wyboru `Update`. |

Powyższe ustalenia pochodzą z odczytu kodu. Działanie usług zewnętrznych sprawdź w odpowiednich pozycjach checklisty.

## Notatka do każdego nieudanego testu

```text
ID testu:
Wersja / system / sposób uruchomienia:
Profil testowy / typ źródła:
Kroki (w tym zaznaczenie, filtr, strona folderu):
Oczekiwany wynik:
Rzeczywisty wynik:
Czy błąd da się powtórzyć:
Czy plik, status lub koszyk faktycznie się zmienił:
Godzina i przejrzany fragment logu / zrzut ekranu:
Klasyfikacja: FAIL / BLOKADA DOSTAWCY / NIE TESTOWANO
```

Nie umieszczaj w zgłoszeniu haseł, tokenów, cookies ani nieprzejrzanych danych prywatnych. Zestawienie końcowe powinno zawierać liczbę PASS, FAIL i NIE TESTOWANO/BLOKADA oraz osobno wynik każdego E2E-01…07. Nie nazywaj całości przetestowaną, jeśli część zależna od konta, dostawcy lub sprzętu nie została wykonana.

## Źródła i zakres weryfikacji dokumentu

| Zakres checklisty | Bieżące źródło |
| --- | --- |
| Kontrakt GUI, układ, skróty, trwałość | [Specyfikacja §3.8](../PROJECT_SPECIFICATION.md#38-qt-quick-desktop), `dj_digger/gui/qml/Main.qml`, `dj_digger/gui/bridge.py` |
| Wejścia SoundCloud, prywatny profil | Specyfikacja §3.1, §9.1, `dj_digger/gui/backend.py`, `dj_digger/services/profile_import.py` |
| Akcje tabeli i statusy | `dj_digger/gui/model.py`, `dj_digger/gui/backend.py` |
| Foldery, lokalne playlisty, skan | Specyfikacja §3.5, §3.7, `dj_digger/gui/backend.py`, `dj_digger/services/local_library.py`, `dj_digger/db.py` |
| Audio | Specyfikacja §3.4 i §3.8, `dj_digger/gui/backend.py`, `dj_digger/gui/qml/Main.qml` |
| Download i bramki | Specyfikacja §3.5, §9.2, §10.2, `dj_digger/gui/backend.py`, `dj_digger/services/downloads.py`, `dj_digger/gates/browser.py` |
| Analiza i eksport | Specyfikacja §3.7, `dj_digger/gui/backend.py`, `dj_digger/decks.py`, `dj_digger/export.py` |
| JSON/CSV i błędy importu | Specyfikacja §8.2, `dj_digger/gui/backend.py`, `dj_digger/links.py` |
| Koszyki i Soundiiz | Specyfikacja §3.6, §10.4, §13.2, `dj_digger/gui/backend.py`, `dj_digger/services/purchases.py` |
| Rozszerzenie, kanał i granice zaufania | Specyfikacja §10.3, §11.4, §13.2, `dj_digger/webext/`, `dj_digger/gui/backend.py` (`connect_browser`, `with_extension`) |
| Preferences i logi | `dj_digger/gui/backend.py`, `dj_digger/gui/bridge.py`, `dj_digger/paths.py` |
| Dotychczasowe testy jako pomoc w doborze przypadków | [tests/test_gui.py](../tests/test_gui.py), [opis implementacji desktopu](implementation/qt-quick-desktop.md) |
| Ograniczenia grafu | [docs/graph-notes.md](graph-notes.md), [publiczny graf JSON](https://djdigger.app/graph/graph.json) — graf nie jest dowodem zachowania QML |

Źródłami nadrzędnymi dla tej listy są bieżący kod oraz właściwe sekcje specyfikacji. Aplikacja nie ma już interfejsu TUI. CLI może zapytać o kategorię przy otwieraniu podsumowania i poprosić o token przy logowaniu. Wpisywany token pozostaje ukryty.
