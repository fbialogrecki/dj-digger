# DJ Digger — plan przyspieszenia playlist i tabeli po audycie

Punktem odniesienia jest działający desktop po [pierwszych optymalizacjach](desktop-performance-plan.md), łącznie z lokalnymi zmianami względem `a7d2872`. Zachowujemy Python, Qt Quick, SQLite, pełne ładowanie playlisty, format danych i ustawienia. Bez stopniowego ładowania, nowych zależności, zmian odtwarzacza i migracji.

**Warunek odbioru** — użytkownik widzi właściwy utwór od pierwszej klatki z wynikiem. Kliknięcie i skrót działają na tym, co widać. Skip obejmuje wszystkie wystąpienia klucza w jednej playliście. Play rozpoczyna od właściwego wystąpienia. Jedyną planowaną różnicą w wyglądzie jest usunięcie obcego błysku statusu.

## Co zmienił audyt

| Ryzyko | Ustalenie | Decyzja |
| --- | --- | --- |
| Krytyczne dla poprawności | Prototyp podmieniał utwory pod istniejącymi indeksami. W jednym wariancie został stary tytuł. W drugim sprawdzono tylko pierwszy tytuł. | Usunąć tę technikę z wdrożenia. Etap 3 zachowuje tożsamość wystąpień i przewiduje pełny reset. |
| Wysokie | Edytor zapisuje zmianę przy utracie fokusu. Komórka ma też stan naciśnięcia, przeciągania i opóźnionego kliknięcia. | Nie zmieniać przypisania aktywnego edytora ani celu rozpoczętego gestu. |
| Wysokie | `flashKeys` identyfikuje utwór bez widoku. W A → B odtworzono błysk Skip przy poprawnym statusie New. | Naprawić wyłącznie warstwę wizualną. Rozdzielić test ręcznego Skip od polecenia kolejki. |
| Wysokie | `patch_rows()` emituje `rowsChanged`, ale nie `columnContentsChanged`. Wyczyszczenie cache nie planuje nowego pomiaru. | Sprawdzić wynik po Skip i Undo z aktywnym filtrem. Nie uruchamiać pełnego pomiaru po każdym oznaczeniu. |
| Średnie | Pominięcie pomiaru tytułu uzależnia geometrię od wszystkich pozostałych kolumn. Samo sprawdzenie szerokości okna nie wystarczy. | Zachować dokładny wzorzec pomiaru, wdrażać skróty oddzielnie. |
| Średnie | `candidate_links()` dla pustych danych od razu zwraca pustą listę. Ocena pewnego dopasowania sklepu używa wszystkich kopii utworu. | Nie szacować zysku z liczby wywołań. Nie deduplikować danych wejściowych dopasowania. |

Przy 10 tys. utworów audyt wykazał około 295 ms przed podmianą modelu, 14 ms w modelu z sygnałami i 186 ms do klatki po podmianie. To niezależne mediany. Około 75 ms pracy GC jest już wliczone. Wynik 88 → 21 ms dotyczył odrzuconego prototypu w izolacji. Nowy wariant wymaga osobnego sprawdzenia.

## 1. Zabezpieczyć Skip i usunąć obcy błysk

**Granice odpowiedzialności.** [Bridge.mark](../dj_digger/gui/bridge.py) przekazuje klucze widocznego zaznaczenia i generację widoku. [Backend](../dj_digger/gui/backend.py) sprawdza aktualność żądania i zapisuje decyzję w zakresie playlisty. Polecenie `skip-track` używa tokenu odtwarzanej pozycji i zakresu kolejki. `send_statuses()` odczytuje status dla aktualnego widoku, a most odrzuca poprawki obcej generacji. Zachować te mechanizmy, blokadę decyzji i kontrolę usunięcia lub ponownego importu playlisty. Nie dodawać zapisu statusu w QML ani cache statusu po samym kluczu.

**Poprawka w [Main.qml](../dj_digger/gui/qml/Main.qml).** Powiązać błysk z generacją wyświetlonych danych na poziomie okna. Zmiana generacji ma odciąć poprzedni efekt również dla tego samego adresu i klucza. Zachować osobną regułę `viewIdentity` dla filtrów i przewijania. Zatrzymać stary timer i animację, wyzerować krycie oraz przywrócić skalę. Obsłużyć też oddanie do puli, ponowne użycie, zmianę przypisania bez puli i wyłączenie animacji. Nie odczytywać całego `desktop.view` w każdej komórce. Zachować błysk w tej samej generacji po filtrze lub sortowaniu, limit `FLASH_LIMIT` i brak błysku dla Played.

**Sprawdzenie.** Tymczasowa baza, dwie playlisty o różnych ID i takim samym tytule. A zawiera 42, 43, 42, B zawiera 42, 44. Pierwsza kopia 42 w A ma dodatkowy tag wyszukiwania. Próby zaczynać z podanego stanu, bez zależności od kolejności testów.

| Próba | Oczekiwany wynik |
| --- | --- |
| Ręczny Skip w A przy ukrytej drugiej kopii 42, potem wyczyszczenie filtra | Obie kopie Skipped. Licznik pominiętych i wynik filtra Skipped wynoszą 2. W SQLite jeden wpis dla zakresu A i klucza 42, bez globalnego Skip. |
| Przy włączonym ruchu potwierdzić aktywny błysk w A i natychmiast pokazać B bez filtrów | Od pierwszej klatki B ma New, właściwy kolor, brak ikony Skip i nakładki. Spóźniony `rowPatch` A niczego w B nie zmienia. Test ma wykrywać błąd przed poprawką, bez czekania na wygaśnięcie efektu. |
| Z filtrem Skipped przejść B → A, otworzyć ponownie tę samą bazę i ponowić filtr | B ma 0 wyników, A ma 2. Niezależny Skip w B i jego cofnięcie pozostawiają A bez zmian. |
| Odtwarzać 42 z A, otworzyć B, zaznaczyć wyłącznie 44 i nacisnąć K przy fokusie tabeli | Skip dotyczy 44 w B. 42 w A pozostaje Played. Kolejka nie przeskakuje. |
| Osobno podczas odtwarzania 42 z A otworzyć B i wysłać `skip-track` z tokenem A | Tylko A otrzymuje Skip, B nadal pokazuje Played. Następny utwór to 43. Ponowienie tokenu nie zmienia pozycji ani historii cofania. |
| Zmienić widok przed obsługą oczekującego oznaczenia, a osobno po rozpoczęciu prawidłowego zapisu A | Stare żądanie przed obsługą odpada. Zakończenie zapisu A nie przenosi statusu na B. Cofnięcie w B odnosi się do pierwotnej decyzji. |

Zachować wcześniejsze reguły [stanu](../dj_digger/state.py). Zdjęcie Skip odsłania bieżący status globalny i plik, również po późniejszej zmianie w B. Played, Opened i Owned pozostają globalne. Aliasy jednej playlisty o wspólnym ID dzielą zakres. Zachować semantykę folderów, CSV, wykluczenia w akcjach zbiorczych i obsługę ręcznie przypisanych plików. Wykorzystać istniejące testy [zapisu](../tests/test_playlist_skips.py), [decyzji](../tests/test_backend_decisions.py) i [sterowania odtwarzaczem](../tests/test_backend_remote.py).

## 2. Pominąć wyłącznie powtórzenie tego samego filtra

W [TrackModel.filter](../dj_digger/gui/model.py) porównać tekst i wszystkie parametry w postaci faktycznie przechowywanej przez model — sklepy, statusy, oba ograniczenia BPM, tonacje i gatunek. Zachować dokładny tekst zapytania używany przez `Bridge.action()` przy eksporcie. Równa liczba wyników ani identyczne klucze nie dowodzą równości filtrów.

- Dla identycznego, już zastosowanego żądania pominąć reset i dodatkowy pomiar. Nie umieszczać tej blokady we wspólnym `refilter()`. Wywołują go również `replace`, `patch_rows`, `update_rows`, `sortBy` i `setSort`.
- Nowe dane zawsze przechodzą przez `replace()`. Zmiana widoku zatrzymuje oczekujący timer, czyści pozostałe filtry i zachowuje wybrany status. Odświeżenie tej samej playlisty zachowuje filtry i przewijanie. Zniknięcie sklepu nadal aktualizuje filtr.
- **Odbiór** — przy przejściu A → B bez zmiany filtrów jeden reset, także z już zastosowanym Skipped. Dla rzeczywistej zmiany filtrów priorytet ma poprawny wynik. Sprawdzić również zapytanie oczekujące na timer, pustą listę i reset filtrów przyciskiem.

## 3. Zmieniać tylko rzeczywiście dodane lub usunięte wiersze

Najpierw zachować dotychczasowe obliczenie końcowego wyniku i kolejności w `TrackModel`. Rozważać szybszą ścieżkę tylko dla zmiany filtra na tym samym zbiorze, przy niezmienionym sortowaniu. Podmiana danych, zmiany statusu i sortowanie pozostają na dotychczasowej ścieżce.

1. Porównywać wystąpienia według tożsamości istniejących obiektów wierszy w tej samej publikacji. Nie porównywać samych kluczy, numerów ekranowych ani treści słowników. Jeśli kolejność i obiekty są identyczne, zaktualizować parametry filtra bez operacji strukturalnych.
2. Jeśli krótsza lista jest podciągiem dłuższej w tej samej kolejności, wyznaczyć jednym przejściem spójne zakresy różnic. Najpierw ustalić cały plan operacji. Zacząć od pojedynczego zakresu, potem sprawdzić małą liczbę zakresów na rzeczywistym filtrze. Przerwać wyznaczanie przy nadmiernym rozdrobnieniu i wybrać reset przed pierwszą zmianą. Nie wykonywać tysięcy przesunięć listy.
3. Usuwać zakresy od końca, wstawiać od początku. Zmieniać `visible` między właściwymi parami `begin…Rows` i `end…Rows` w wątku Qt. Zachować prawidłowe indeksy i liczbę wierszy przy każdym sygnale. Nie zastępować operacji strukturalnych przez `dataChanged`. Po zakończeniu raz uaktualnić liczniki, stan akcji, dostępność, kursor i pomiar kolumn. [Kontrakt modelu Qt](https://doc.qt.io/qt-6/qabstractitemmodel.html#subclassing)
4. **Pełny reset z góry** dla zamiany jednych wystąpień na inne, niepewnej tożsamości, zmiany kolejności lub zbyt wielu zakresów. Po przesunięciu kolumny w Qt 6.11 zachować reset z `clearRowReordering()` przed wzrostem tabeli. Uwzględnić przywrócenie układu z ustawień, przeciągnięcie i cofnięcie ruchu. Sam powrót kolumn na pierwotne miejsca nie dowodzi usunięcia mapy wierszy. Sprawdzać ten przypadek w osobnym procesie, bo wcześniejsza awaria kończyła aplikację.
5. **Interakcje w toku.** Nie przełączać wierszy pod naciśniętym przyciskiem, przeciąganiem ani edytorem. Przy zmianie wyniku anulować nieaktualny `slowClick` i odroczony wybór. Własność edycji ustalić przy jej rozpoczęciu. Zachować zapis raz po Enter lub utracie fokusu i anulowanie po Esc. Nigdy nie wysyłać `rename` dla nowej zawartości komórki. Jeśli trzeba odłożyć filtr do zakończenia gestu, zastosować tylko ostatni aktualny filtr tego widoku.

**Odbiór** — w rzeczywistym `TableView` przejść od dużej listy przez mały wynik, inny wynik tej samej długości i zero z powrotem do pełnej listy. Sprawdzić również zawężenie i rozszerzenie po przewinięciu. Porównać tekst, ikonę, numer źródłowy, zaznaczenie i postęp widocznych komórek z oczekiwanymi wystąpieniami. Dla wybranego wyniku potwierdzić klucze i generację wysłane przez `Bridge.mark`, a dla Play na drugiej kopii sprawdzić kolejność, pozycję startową i numery źródłowe w żądaniu. Sprawdzić klawiaturę, dostępny opis wiersza, zakres Shift i akcje zaznaczonych oraz wszystkich widocznych. Kolejka rozpoczęta wcześniej zachowuje kolejność. W Unhandled obie kopie znikają po Skip i wracają po cofnięciu.

Jeśli zysk przy typowych filtrach nie powtarza się albo wymaga złożonych wyjątków, pozostawić etap 2 i dotychczasowy reset. Dalsze etapy są niezależne od powodzenia tego eksperymentu.

## 4. Uprościć komórki bez zmiany wyglądu

W `trackTable` zachować wspólną geometrię, tekst, fokus, obramowania, podświetlenia, postęp, mysz, drag and drop, edycję i dostępność. Najpierw tworzyć odznaki sklepów i komponent BPM lub tonacji tylko w odpowiednich kolumnach logicznych. Następnie rozważyć ikony tytułu i statusu. Zachować miejsce na ikony, położenie tekstu oraz zależności między etykietą, ikoną, tłem statusu i animacją. Bez asynchronicznego pojawiania się treści i dodatkowego ładowania każdej prostej warstwy.

- Zachować `reuseItems`. [Qt może nadal aktualizować komórki w puli](https://doc.qt.io/qt-6/qml-qtquick-tableview.html#reusing-items). Przy ponownym użyciu odtworzyć stan z bieżących ról, w tym właściwy kolor, aktywny odsłuch, postęp, dostępność edycji i podpowiedzi. Zachować `Text.PlainText`, oznaczenie YouTube i ograniczenia akcji. Nie uzależniać każdej komórki od całego widoku.
- **Odbiór** — przed zmianami zapisać dwa widoki referencyjne na syntetycznych danych. Jasna playlista z zaznaczeniem, Skip, sklepami i odsłuchem oraz ciemna kompaktowa lista lokalna z BPM, tonacją i fokusem. Porównać je po zmianach przy tej samej czcionce, skali, rozmiarze i ustalonym stanie animacji. Sprawdzić wysokości 28 i 24 px, wyrównanie nagłówków, ikony, kontrast, obcinanie tekstu i obramowania po przesunięciu kolumn. Osobno sprawdzić ruch, postęp, podpowiedzi, edycję i przewijanie folder → lista mieszana → folder. Nie akceptować zysku kosztem opóźnionych ikon lub wolniejszego przewijania.

## 5. Zmniejszyć koszt dopasowania kolumn

W [modelu](../dj_digger/gui/model.py) i `Main.qml` oddzielić poprawność od opcjonalnych skrótów. Po każdym kroku porównywać końcową szerokość z dokładnym wzorcem w [testach tabeli](../tests/test_gui_table.py).

- **Najpierw zmiany statusu.** Zachować natychmiastowe usunięcie pamiętanych tekstów po zmianie danych, także po wylogowaniu z YouTube. Po zmianie składu wyników przez Skip lub Undo zaplanować jeden pomiar zależnych kolumn po zakończeniu aktualizacji. Sprawdzić przypadek zniknięcia i powrotu najszerszego wykonawcy. Dla samego statusu przy niezmienionym składzie ograniczyć pracę do automatycznej kolumny statusu, gdy potrzeba. Zwykła zmiana postępu nie uruchamia skanowania playlisty.
- **Numer pozycji.** Sprawdzić możliwość pomiaru jednego reprezentatywnego numeru dla cyfr o potwierdzonej równej szerokości w aktualnej czcionce i skali. Samo ustawienie `tnum` nie jest testem wyniku. Używać najdłuższego widocznego numeru źródłowego, nawet gdy jedyny wynik ma numer 10 000. Dla pustej listy uwzględnić nagłówek. Przy wątpliwościach zachować pełny pomiar.
- **Tytuł.** Pominąć pobieranie tekstów tylko wtedy, gdy po odjęciu faktycznych szerokości pozostałych widocznych kolumn pozostaje co najmniej 240 px. Uwzględnić minima, ręczne szerokości i kolejność. Odróżnić pomiar odłożony od zmierzonej wartości. Wymagać poprawnego wyniku również po przeciągnięciu separatora, ukryciu kolumny, zmianie panelu bocznego, języka, czcionki, skali i przejściu przez próg w obu kierunkach. Jeśli wymaga to dodatkowych pętli układu lub powoduje skok szerokości, zostawić obecny pomiar. Nie skanować listy wewnątrz `columnWidthProvider`.
- **Bez zmian** pozostają ręczne dopasowanie pełnej przefiltrowanej zawartości poza ekranem, dokładne marginesy, reset, zapis wyłącznie ręcznych szerokości według logicznych kolumn i przywracanie ich po restarcie. Nie zapisywać wartości zastępczych. Nie usuwać `forceLayout()` tylko dla lepszego wyniku pomiaru.

## 6. Ograniczyć pracę backendu bez zmiany wyników

- W [Backend.publish i row_value](../dj_digger/gui/backend.py) pominąć rozpoznawanie pustej tonacji i przenieść poza pętlę tylko dane stałe w obrębie jednej publikacji. Zachować kontrolę aktualności po pracy w tle, lokalne ścieżki, status w zakresie playlisty i metadane każdego wystąpienia. Nie wyłączać GC ani nie dodawać trwałego cache.
- Współdzielenie wyniku [candidate_links](../dj_digger/links.py) rozważyć tylko w obrębie jednego wiersza po nałożeniu decyzji sklepów. Obecnie klasyfikacja i [ocena pobrania](../dj_digger/services/downloads.py) są w różnych przebiegach. Nie przechowywać list kandydatów dla całej playlisty. Jeśli potrzebna byłaby dodatkowa kopia wszystkich danych, pozostawić dwa wywołania. Zachować kolejność, źródło i reguły bramek, walidację URL i ponowną kontrolę przed wykonaniem akcji.
- Zachować wszystkie wystąpienia dla [oceny dopasowań sklepów](../dj_digger/services/store_search.py). Odczyt decyzji już używa unikalnych kluczy, zaś `_match()` sprawdza każdą kopię. Nie zastępować tej struktury jednym utworem na klucz.
- **Odbiór** — porównać wiersze i dostępne akcje przy dwóch kopiach z odmiennymi metadanymi, pustych danych, sklepie, bramce, hubie, bezpośrednim pobraniu, odrzuconym adresie i pliku lokalnym. Wykorzystać testy linków, sklepów i pobierania. Bez wywołań zewnętrznych.

## 7. Sprawdzić krótsze oczekiwanie po wpisaniu tekstu

Dopiero po ustabilizowaniu tabeli porównać 80 i 120 ms przez rzeczywiste pole wyszukiwania. Zachować jeden timer. Każde żądanie jawnie wybiera opóźnienie — 80 ms dla tekstu, dotychczasowe 120 ms dla statusu, sklepów, BPM, gatunku, tonacji i zmian odsłuchu. Ostatnie żądanie uwzględnia wszystkie bieżące ustawienia. Reset zatrzymuje timer po wyczyszczeniu pól.

**Odbiór** — szybko wpisać i skasować tekst, zmienić status, przełączyć playlistę przed upływem timera i sprawdzić wynik oraz cel K po powrocie fokusu do tabeli. Podczas pisania K nadal wpisuje literę. Nie zmieniać zakresu akcji przez wyprzedzające zastosowanie oczekującego filtra. Jeśli skrócenie opóźnienia powoduje przycięcia lub brak odczuwalnej poprawy, zachować 120 ms.

## Kolejność i odbiór końcowy

1. **Przed pracami** zachować odniesienie do bieżących plików z lokalnymi zmianami, dwa obrazy kontrolne i jeden wynik [benchmarku desktopu](../scripts/desktop_benchmark.py). Użyć tego samego scenariusza przed i po. Jeśli mierzymy powrót z filtra, objąć pomiarem istniejące czyszczenie aż do klatki w obu wersjach. Obecny skrypt pomija czas czyszczenia i opóźnienie pola tekstowego.
2. **Wdrożenie** — etap 1 jako pierwszy. Potem kolejno 2–5 w obrębie tabeli, równolegle można prowadzić 6. Na końcu 7. Każdą opcjonalną optymalizację oceniać oddzielnie. Odwrócenie eksperymentu nie może wycofać poprawki Skip ani wymagać odtwarzania bazy.
3. **Podczas prac** uruchamiać tylko testy dotkniętego obszaru. Rozbudować istniejące próby Qt o brakujące obserwacje. Do sprawdzenia sygnałów w etapie 3 użyć [QAbstractItemModelTester](https://doc.qt.io/qt-6/qabstractitemmodeltester.html) z QtTest na małej liście, poza benchmarkiem. Osobno potwierdzić rzeczywiście wyświetlone komórki i cele akcji. Przypadek zmiany kolejności kolumn i wzrostu liczby wierszy uruchomić osobno.
4. **Po integracji** sprawdzić scenariusze Skip, wygląd i mediany otwierania, oznaczania, filtrowania, czyszczenia oraz przewijania. Ta sama maszyna, Qt, renderer, rozmiar i dane. Wyniki porównywalne z rozrzutem oznaczyć jako nierozstrzygające. Bez progów czasowych w CI. Nie deklarować zysku RAM bez porównania pamięci procesu po takich samych cyklach. Wskazać rzeczywiście sprawdzone systemy i renderery.
5. **Dokumentacja i kontrole** — opisać dopiero wdrożone zachowanie w §3.8 specyfikacji, zachować zgodność z §3.3 i §6.2. Po zmianie specyfikacji odświeżyć mapę przez `python3 scripts/spec_section_map.py`. Dane syntetyczne, tymczasowe profile i bazy. Polecenia z katalogu głównego, benchmark tylko przed i po, pełne testy na końcu.

```bash
uv run --frozen --extra dev --extra gui --python 3.12 python scripts/desktop_benchmark.py --repeats 5
python3 scripts/spec_section_map.py --check
uv run --frozen --extra dev ruff check .
uv run --frozen --extra dev pytest
uv run --frozen --extra dev --extra gui --python 3.12 pytest tests/test_gui.py tests/test_gui_table.py tests/test_gui_toolbar.py tests/test_gui_player.py tests/test_playlist_workflows.py tests/test_gui_media_keys.py tests/test_backend_decisions.py tests/test_backend_remote.py tests/test_playlist_skips.py tests/test_gui_owned.py tests/test_gui_imports.py::test_youtube_rows_carry_their_mark_and_open_only_at_youtube
```
