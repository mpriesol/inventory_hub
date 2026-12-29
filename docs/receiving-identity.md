# Príjem: identita produktu a opakovanie skenov

Aktuálny vstup `/receiving` má aj [zmiešaný príjem podľa EAN](mixed-receiving.md): jedna dávka môže obsahovať viac dodávateľov/faktúr a účtuje sa jedným potvrdením. Nasledujúci dokument opisuje aj pôvodný detail jednotlivej príjemky a zdieľané kontroly identity.

Dokončenú príjemku možno bezpečne opraviť cez [storno, znovuotvorenie a vratný archív](receiving-recovery.md). Operácie vyžadujú dôvod a potvrdenie náhľadu; pôvodné pohyby ani skeny sa nemažú. Archív nemení množstvá.

Príjem rozlišuje fyzický tovar a služby podľa `products.item_type`. Výslovný prepočet nákupného balenia na základnú skladovú jednotku zachová faktúrové množstvo/cenu; podrobný kontrakt vrátane presnosti, opakovania a migrácie 031 je v [jednotkách skladu](stock-units.md).

Pri chýbajúcej karte použite **Založiť skladové karty** a [spoločnú politiku identity/SKU](sku-policy.md). Zaúčtovanie príjemky už nezakladá novú kartu z dodávateľskej predpony: vráti konkrétny riadok vyžadujúci prípravu. Existujúce overené karty a ich historické kódy zostávajú použiteľné. Uloženie karty, prijaté množstvá a publikovanie sú oddelené; návrat z prípravy nemení faktúrové ceny ani prijaté kusy.

Skenovanie a kontrola identity pracujú s údajmi v Hube. Dokončenie príjmu zapíše pohyby a nákupné ceny do lokálneho skladu. Existujúci trigger `stock_sync_dirty` potom sprístupní zmenu pravidelnému delta_v1 workeru pre už autorizované a zapnuté e-shopy; HTTP finalizácia priamo nevolá Upgates a nič nezapína.

Výslovná konsolidácia duplicitnej identity má predvolene vypnutú možnosť zachovať jednoznačné fakturačné väzby a pozastavený príjem na ponechanej karte. Kontroluje rovnakú surovú identitu ako finalizácia aj obohatené zobrazenie príjmu a nemení riadky, ceny, množstvá, stav ani uložené `NULL` priradenie. Priamy importný draft alebo identita vyradenej karty zostáva blokovaný. Fyzické prijatie je naďalej samostatná operácia; [kontrakt konsolidácie](product-consolidation.md#explicit-keeper-invoice-and-paused-receiving-preservation) opisuje dôkazy, zámky a obmedzenia. Ak inú operáciu blokuje krátky lease dodávateľskej konfigurácie, asynchrónna cesta vráti `supplier_configuration_busy` (409); obsluha zachová pôvodný request UUID a pravidlá obnovy konkrétnej operácie.

## Pre obsluhu

- Zoznam položiek sa otvorí automaticky. Šípky pri prijatom množstve pridajú alebo odoberú jednu fakturovanú jednotku; ceruzka umožní zadať presné množstvo. Počas ukladania alebo čakajúcich skenov sú ručné zmeny blokované. Pri stratenej odpovedi sa najskôr načíta uložený stav, aby ďalší klik nevychádzal zo starého množstva.
- Stĺpec EAN uprednostní kód z faktúry, potom overené kódy jednoznačne priradeného produktu a napokon kód z katalógu rovnakého dodávateľa podľa presného dodávateľského SKU. Katalógový zdroj je označený; samotné zobrazenie kódu ešte nezakladá skladovú kartu ani identitu pre skener. Pri konflikte sa náhradný kód nedoplní.
- **Dokončiť aj bez všetkých položiek** umožní po výslovnom potvrdení uzavrieť historickú faktúru aj s neprijatými riadkami alebo nulovým príjmom. Do skladu vstúpi iba zadané prijaté množstvo. Už predané alebo neprítomné kusy nechaj neprijaté; tlačidlo nedoplní chýbajúce množstvá. Doklad sa presunie do dokončených a opakovanie nevytvorí ďalšie pohyby.
- Každý nový sken pripočíta zadané množstvo. Desať samostatných skenov toho istého EAN pridá desať kusov. Rýchle opakované skenovanie nie je blokované časovým oknom.
- Ak sa odpoveď stratí, opakuj pôvodnú operáciu. Rovnaká operácia nepripočíta množstvo druhýkrát. Nový fyzický sken musí zostať samostatnou operáciou.
- Ak rovnaký kód zodpovedá viacerým faktúrovým riadkom, systém svojvoľne nevyberie prvý. Riadky môžu mať rozdielne nákupné ceny. Použi výslovný výber riadka, ak ho klient podporuje, alebo existujúcu ručnú úpravu jeho prijatého množstva.
- Sken môže použiť EAN z faktúry, kód dodávateľa, celý produktový kód alebo ďalší evidovaný overený EAN už priradeného produktu.
- Rozpor kódu, EAN a uloženého produktu treba opraviť pred príjmom. Ani „dokončiť napriek neprijatým riadkom“ neobíde konflikt identity.
- Pri dokončení sa kontroluje aj produkt, ktorý bol priradený už pri otvorení faktúry. Zmena jeho identifikátorov medzi otvorením a dokončením nemôže potichu naskladniť iný produkt.
- Jeden fyzický produkt môže mať viac EAN aj viac dodávateľských kódov. Rovnaký krátky neoverený číselný kód sám osebe nespája produkty od rôznych dodávateľov.
- Dokončený alebo zrušený príjem sa pri opätovnom otvorení zobrazí iba na čítanie. Šípka späť aj **Ukončiť** vrátia zoznam bez pozastavovania, ďalšieho dokončenia či zmeny skladu. Pozastavený príjem treba najskôr obnoviť cez **Pokračovať** na zozname príjmov.
- Pred skenovaním sa vždy načíta aktuálny stav relácie. Samotných 100 % prijatých položiek neznamená, že príjem bol dokončený; rozhoduje uložený stav. Pri odchode z rozpracovaného príjmu sa stav znovu overí a až potom sa príjem pozastaví. Ak pozastavenie zlyhá a server stále eviduje rozpracovaný príjem, stránka zostane otvorená s chybou.
- Nepotvrdené skeny dokončeného alebo pozastaveného príjmu možno overiť pôvodným tlačidlom opakovania. Samotná neodosielajúca sa uložená fronta neblokuje návrat na zoznam a nezmaže sa pri odchode. Počas práve prebiehajúcej požiadavky treba počkať na odpoveď.

Server kontroluje stav príjmu pod zámkom aj pri priamom API volaní. Nový sken, ručná zmena množstva, prijatie všetkých riadkov, reset a prvé dokončenie sú dovolené iba pre nový alebo rozpracovaný príjem. Pozastavený príjem treba obnoviť; zrušený sa nesmie zaúčtovať ani s `force=true`. Úspešný pôvodný sken možno naďalej overiť jeho UUID a dokončenie opakovať bez ďalšieho pohybu. Čiastočne aj vôbec neprijaté riadky vyžadujú výslovné `force=true`; potvrdenie neobchádza kontroly identity a ceny.

Nové HTTP skeny, ručné zmeny množstva a pohyby dokončeného príjmu zapisujú identitu prihlásenej obsluhy (`user:<id>`, prípadne spoločný `operator-token`). Klientsky údaj `scanned_by` nemôže nahradiť túto identitu. Historické záznamy sa nemenia a opakovanie úspešnej požiadavky zachová pôvodného autora. Použitie spoločného tokenu nerozlišuje konkrétnych ľudí; na to používaj samostatné účty.

Založenie príjmu prijíma faktúrový názov z indexu alebo jeho tvar `dodávateľ:názov`. Prefix musí patriť zvolenému dodávateľovi. Odkaz nemôže obsahovať cestu, zakódované oddeľovače ani odkazovať cez symlink; číta sa iba existujúci CSV dokument v priečinku faktúr daného dodávateľa. Neplatný odkaz sa odmietne pred prístupom do databázy.

Rovnaké obmedzenie názvov a súborových ciest platí aj pre starší JSON režim príjmu. Vyhľadanie relácie, história, súhrny, dokončenie a zápis indexu nesmú nasledovať symlinky ani meniť súbory mimo pevne určených priečinkov dodávateľa.

Kompletná administrácia opráv identifikátorov a priraďovanie neskôr prijatej faktúry k už vykonanému príjmu zostávajú ďalšími krokmi. Chýbajúca nákupná cena vo faktúrovom príjme sa naďalej musí vyriešiť pred jeho dokončením. Samostatný príjem bez známej ceny používa existujúci postup v [dokumentácii nákupných vrstiev](fifo.md).

## Overený zdroj faktúry a medzisúbor CSV

Bežný postup je **pôvodný dodávateľský doklad → konkrétny parser → uložené údaje → potvrdený fyzický príjem**. CSV je medzisúbor parsera. Samotný názov súboru, stĺpec `CURRENCY=EUR` alebo údaj od klienta nepotvrdzujú menu ani cenu bez DPH.

Nahratie vo Faktúrach, Príjme alebo Dodávateľoch používa spoločný archív a prípravu zdroja. Všeobecný CSV upload možno archivovať. Overený podklad na fyzický príjem vyžaduje konkrétny zdroj a parser z tabuľky.

| Zdroj | Overenie pred založením príjmu |
| --- | --- |
| SK Profi Bike / Zookee / ARIGA PDF | Pôvodné uložené PDF sa znovu overí existujúcim dodávateľským parserom. Číslo a otlačok dokladu aj normalizované CSV musia zodpovedať pôvodnému dokumentu. Zookee zachová vlastný ISDOC prepočet doložených EUR hodnôt. [ARIGA](ariga.md) overí EUR tabuľku a poštovné; do príjmu vstupujú iba tovarové riadky s pôvodnou cenou bez DPH. |
| Lasting PDF / ISDOC | Ten istý overený ISDOC v oboch formátoch. Pôvodný dokument, identita a CSV sa pri príjme overujú. Doprava zostáva v archíve. [Postup pre Lasting](lasting.md). |
| Northfinder PDF | Money S5, textové PDF v EUR. Overuje sa každá strana, fakturované množstvo a čisté i hrubé sumy. Príjem použije cenu po zľave bez DPH vytlačenú pri tovare. Doprava a samostatná zľava patria k finančným riadkom v archíve. Ak v doklade chýba EAN, použije sa existujúca overená identita podľa kódu dodávateľa. |
| Northfinder XLSX | Uložený originál musí obsahovať konkrétne stĺpce množstva, jednotkovej ceny v EUR, čistého a hrubého súčtu. Overuje sa presnosť čísiel, čistý súčet množstvo × cena, hrubý súčet a zhoda s medzisúborom. Všeobecný stĺpec `Price` ani nahradenie chyby nulou nestačia. |
| Paul Lange CSV zo sťahovania | Vyžaduje sa dôkaz dodávateľského stiahnutia vrátane čísla dokladu, zhodný otlačok obsahu a výslovne uložená konfigurácia EUR/cena bez DPH. Číslo z dôkazu musí zodpovedať indexu; predvolené hodnoty normalizácie konfigurácie tento dôkaz nenahrádzajú. |

Pri starších Paul Lange súboroch bez dôkazu stiahnutia použite existujúce **obnovenie faktúr**. Adaptér porovná uložený súbor s čerstvo stiahnutým originálom. Pri zhode doplní dôkaz a zachová stav príjmu aj poznámky; pri rozdiele pôvodný súbor neprepíše a vráti konflikt. Samotné preskočenie už existujúceho súboru mu dôveryhodnosť nepridelí. Názov cieľového dokladu sa nemení.

SK Profi Bike účtuje aj dopravu (kód 02, Doprava) a úpravu ceny (kód 06, Bonus za rýchlu platbu). Presná dvojica kódu a názvu určuje službu. Suma a znamienko ostávajú podľa originálu. Pre tieto riadky sa neponúka vytvorenie karty ani príjem. Pri historickom CSV obsahujúcom tieto služby sa musí presne zhodovať pôvodný súbor a odtlačok s výsledkom z PDF. Príjem dostane iba tovar, archívne súbory ostávajú nezmenené. Staršiu rozpracovanú reláciu so službou treba skontrolovať pred dokončením.

Spoločná služba `services/receiving_source.py` odmieta nečíselné, záporné, nekonečné a príliš presné hodnoty, chybné počty stĺpcov aj duplicitné hlavičky. Množstvo má najviac tri a jednotková cena štyri desatinné miesta. Chýbajúca cena zostáva `NULL`; nie je nulou a bežný fyzický faktúrový príjem ju naďalej odmietne. Výslovne doložená nulová cena bonusu zostáva povolená. Cudzia mena alebo cena s DPH sa nepreznačí na EUR bez DPH; nevymýšľa sa kurz ani daňový prepočet.

Nová relácia uloží otlačok zdroja a overenú snímku faktúrových riadkov, meny a základu ceny. Kontrola duplicitného zdroja používa zámok dodávateľa a existujúci unikátny index `receiving_sessions.source_hash`. Rovnaký doložený dokument pod iným názvom nemá založiť druhý fyzický príjem; odpoveď uvedie existujúcu reláciu. Zmenený obsah rovnakého dokladu sa odmietne. Faktúrové údaje sa pred prvým zaúčtovaním porovnajú s overenou snímkou, nezávisle od prijatých množstiev a nákupného prepočtu.

**Identita dokladu nie je totožná so zoznamom položiek.** Dve skutočné faktúry môžu mať rovnaké položky, množstvá aj ceny, a teda rovnaký normalizovaný CSV. Ak obe PDF príjemky majú rozdielne čísla overené z pôvodného dokladu, samotná zhoda CSV ich nezablokuje ako duplikát. Pri Paul Lange otlačok spája obsah so zdrojovo doloženým číslom dokladu zo sťahovania; premenovanie lokálneho súboru toto číslo nemení. Rozdielne overené doklady preto možno prijať samostatne, rovnaký doklad iba raz.

Northfinder XLSX a historické relácie bez uloženého otlačku nemusia poskytovať porovnateľný dôkaz rozdielnych čísel dokladov. Tam zostáva zhoda obsahu konzervatívnou blokáciou možného dvojitého príjmu. Môže preto vyžadovať doloženie a vyriešenie aj pri dvoch skutočne samostatných dodávkach s totožným CSV; zmena názvu súboru ani vymyslené číslo nie sú podporovaným riešením. Táto hranica sa nesmie vykladať ako dôkaz, že rovnaké položky vždy znamenajú tú istú faktúru.

Rozpracovaná staršia relácia bez otlačku musí najprv preukázať svoj pôvod z uloženého dokumentu a zhodu s už uloženými faktúrovými riadkami. Overenie sa uloží v transakcii príjmu a neprepisuje historické pohyby. Chýbajúci alebo rozporný podklad neumožní nové zaúčtovanie ani s `force=true`. Opakovanie už dokončeného príjmu naďalej vráti pôvodný výsledok bez ďalšej kontroly zdroja, pohybu alebo zmeny histórie.

Stabilné chybové kódy sú `receiving_direct_csv_unsupported`, `receiving_spreadsheet_supplier_unsupported`, `receiving_csv_invalid`, `receiving_source_unverified`, `receiving_source_currency_unsupported`, `receiving_source_vat_unverified`, `receiving_source_changed` a `receiving_source_duplicate`. Nejde o aktiváciu skladu ani o nové publikovanie do e-shopov; zmena nevyžaduje migráciu databázy.

## Založenie skladových kariet z príjemky

Príjemka používa ten istý zoznam produktov ako Hub. Existencia skladovej karty a počet fyzických kusov sú dve samostatné informácie. Pri položkách sa zobrazuje stav karty a **Náš sklad** v sklade danej príjemky; neoverený historický stav sa nezobrazuje ako potvrdená nula.

| Stav karty | Význam a ďalší krok |
| --- | --- |
| Spárovaný | Jednoznačne existujúca karta; možno ju otvoriť. |
| Základná karta | Karta založená predchádzajúcim príjmom bez dokončeného produktového obsahu; **Doplniť údaje karty** otvorí spoločnú prípravu. |
| Len vo feede | Dodávateľský produkt je v načítanom katalógu, ale karta v Hube chýba. |
| Nenájdený | V overenom načítanom katalógu ani v Hube sa nenašla jednoznačná zhoda; príprava vychádza z faktúry. |
| Nejasná zhoda | Identifikátory si odporujú alebo existuje viac kandidátov; treba opraviť identitu pred založením. |
| Feed sa nepodarilo overiť | Chýba použiteľný katalógový podklad. Nejde o potvrdenie, že produkt vo feede neexistuje. |

**Vybrať chýbajúce produkty** a **Založiť skladové karty (N)** otvoria existujúci editor `/product-import` s konkrétnymi vybranými položkami. Feed poskytne produktové údaje; pri položke bez feedu sa použije dostupný názov, kód a EAN faktúry. Chýbajúce údaje možno doplniť ručne alebo cez spoločnú voliteľnú AI prípravu s oficiálnymi zdrojmi. Predajná cena, DPH, EAN ani dostupnosť sa nevymýšľajú. Rovnaký produkt na viacerých riadkoch faktúry sa pripraví iba raz; faktúrové riadky, bonusy, množstvá a rozdielne nákupné ceny zostanú samostatné.

Rozpracovaná príprava je trvalo naviazaná na príjemku. Opakované otvorenie pokračuje v uloženom koncepte. **Späť na príjem faktúry …** vráti tú istú príjemku; pozastavený príjem možno obnoviť bez straty prijatých množstiev. Uložené karty sa opäť overia spoločným resolverom. Konflikt sa nesmie vyriešiť vytvorením duplicity.

Uloženie kariet **nemení fyzický sklad ani faktúrovú nákupnú cenu**. Pohyby a FIFO vzniknú až bežným dokončením príjmu podľa pôvodných prijatých množstiev a jednotkových cien faktúry. Samostatné voľby BIKETREK, xTrek a AI používajú [spoločný importný postup](product-imports.md). Uloženie iba do Hubu je možné aj bez kompletných obchodných údajov; publikovanie do e-shopu naďalej vyžaduje platné ceny, DPH, kategóriu a ostatné kontroly.

### API prípravy kariet

Pod cestou `/suppliers/{supplier_code}/receiving/sessions/{session_id}`:

| Metóda a koncovka | Úloha |
| --- | --- |
| `GET /products` | Čítací prehľad identity, katalógového zdroja, potvrdeného vlastného skladu a prepojených konceptov. |
| `POST /products/prepare` | Založenie alebo opätovné otvorenie prípravy pre `line_ids`; načíta zdroje na serveri. |
| `POST /products/reconcile` | Opätovné overenie a priradenie uložených kariet do nedokončeného príjmu; bez zmeny množstiev. |

Rozšírenie používa existujúce JSON dokumenty príjemky a importných konceptov, bez novej SQL migrácie. Bežné čítanie nevolá dodávateľské portály ani e-shopy; príprava nadväzuje na aktuálne uložený katalóg a existujúci importér.

Tieto tri nové endpointy vyžadujú operátorské prihlásenie a vracajú `Cache-Control: no-store`. Testy `test_receiving_products_db.py` a importné regresie pokrývajú výpadok feedu, overenú zhodu viacerých EAN, odlišný kód vo feede a na faktúre, opakované uloženie, zachovanie ručných údajov a pôvodného SKU, návrat do tej istej príjemky a oddelenie založenia karty od skladového pohybu. Databázové prípady používajú iba izolovanú testovaciu schému; UI scenáre používajú syntetické odpovede.

## Spoločná identita

`services/product_identity.py` je spoločný resolver pre načítanie z e-shopov, objednávky, lokálny katalógový import a faktúrový príjem. Presný spoločný SKU má prednosť ako identifikátor. Overené EAN/UPC a kód dodávateľa v rámci konkrétneho dodávateľa sú ďalšie kontrolné dôkazy. Rôzni vlastníci týchto dôkazov znamenajú konflikt, nie automatické zlúčenie. Zmena iba veľkosti písmen SKU je tiež konflikt.

Pri lokálnom príjme/importoch resolver nevyužíva rodiča ani mapovanie konkrétneho e-shopu. Pokladňový produkt xTrek preto nemení skladovú identitu variantu. Existujúca podpora jednoznačného overeného EAN umožňuje nájsť fyzický produkt aj cez ďalší dodávateľský kód; jeho kanonický SKU sa pritom nemení.

Uložený `ReceivingLine.product_id` sa odovzdáva ako `expected_product_id` a porovnáva s aktuálnymi dôkazmi. Neexistujúci alebo neaktívny produkt sa neprijme. Aj jednoznačný dodávateľský kód musí súhlasiť so známymi overenými EAN produktu.

Zápisy identity pri dokončení príjmu používajú ten istý transakčný advisory lock `IDENTITY_WRITE_LOCK` ako registrácia katalógového importu a načítanie produktov. Až po vyriešení všetkých prijatých riadkov sa zamykajú zostatky a zapisujú skladové pohyby. Konflikt vracia celú nedokončenú transakciu späť. Pri súbežnom príjme rovnakého overeného EAN od dvoch dodávateľov vznikne jedna fyzická identita s dvomi dodávateľskými identifikátormi.

Zložené EAN z faktúry sa zachovajú v `receiving_lines.ean` a pri zápise sa rozdelia na jednotlivé identifikátory. Úvodné nuly sa nestrácajú. Udalosť ručnej zmeny množstva odkazuje na faktúrový riadok a do poľa kódu ukladá jeden overený EAN, prípadne reálny dodávateľský alebo kanonický SKU do 100 znakov. Dlhý pôvodný zdroj EAN zostáva celý na riadku; kód sa neskracuje na vymyslený identifikátor. Nový neznámy produkt vyžaduje prípravu karty podľa spoločnej značkovej politiky SKU. Existujúci produkt možno naďalej identifikovať overeným EAN; staré SKU s `EAN-` sa nemenia. Samotný EAN už nevytvára nové náhradné SKU neznámeho produktu.

Príjem výslovne dopĺňa jednoznačnú väzbu na dodávateľskú ponuku, aby ďalší skladový feed našiel ten istý produkt. Pravidlá konfliktov a dodávateľských väzieb sú v [supplier-identity.md](supplier-identity.md).

## Krabice pri príjme jednej faktúry

Dodávateľský GTIN krabice má osobitný [register balení](stock-units.md#dodávateľské-balenia).
Pri jeho skene je vstupné množstvo počet celých krabíc. V udalosti zostáva pôvodný kód a prírastok v nákupnej jednotke, odpoveď obsahuje aj `pack` s ID, počtom krabíc, kusmi v krabici, celkovým počtom a EAN kusu. Bežný sken používa doterajšiu jednotku. Skontrolujte riadky označené `pack_unit_required` pred príjmom.

## API skenera

`POST /suppliers/{supplier_code}/receiving/sessions/{session_id}/scan`

```json
{
  "code": "4006381333931",
  "qty": 1,
  "scanned_by": "scanner",
  "request_id": "8ad719ce-894c-4a9f-97b3-5e70c62ac61f",
  "line_id": 123
}
```

`line_id` je voliteľný výber konkrétneho faktúrového riadka. Musí patriť danej relácii a zodpovedať naskenovanému kódu. `request_id` je voliteľné kvôli starším klientom, ale nový klient ho posiela vždy. Starší klient bez UUID má pôvodnú sémantiku: každá požiadavka je nový sken, bez záruky bezpečného opakovania po výpadku.

Odpoveď naďalej obsahuje `status`, `line`, `summary`; dopĺňa `request_id` a `replayed`. `line.id` umožňuje výslovný výber pri nejednoznačnosti. `line.product_code` pri známom produkte zobrazuje jeho kanonický SKU; pri ešte nepriradenom riadku zostáva odvodený návrh dodávateľského kódu s prefixom.

Odpovede s položkami obsahujú aj `display_ean` a `ean_source` (`invoice`, `product`, `supplier_catalog` alebo `null`). Služba `receiving_barcodes.py` číta zdroje dávkovo bez zmeny pôvodného `line.ean`, fingerprintu, produktových väzieb či skladu. Historické odpovede opakovaných skenov môžu tieto doplnkové polia postrádať; klient po opakovaní používa aktuálny súhrn.

- Nové UUID: nová operácia a jeden `ScanEvent`.
- Rovnaké UUID a rovnaká relácia, orezaný kód, množstvo, pracovník a výber riadka: pôvodná uložená odpoveď s `replayed: true`, bez ďalšieho pripočítania a udalosti.
- Rovnaké UUID s iným obsahom alebo v inej relácii: HTTP 409, `detail.code = scan_request_conflict`.
- Viac zhodných riadkov bez výberu: HTTP 409, `scan_line_ambiguous`, zoznamy `line_ids` a `line_numbers`.
- Výber nesúvisiaceho riadka: HTTP 409, `scan_line_mismatch`.
- Rozpor identity: HTTP 409, `receiving_identity_conflict`, podľa dostupnosti aj riadok, kandidáti a dôvody.
- Pripočítanie nad rozsah databázového množstva: HTTP 409, `scan_quantity_out_of_range`.

Neúspešná transakcia neukladá úspešné potvrdenie UUID. Úspešný sken možno zopakovať aj po pozastavení či dokončení relácie. Jeho uložená odpoveď je historická: napríklad po ďalších skenoch alebo ručnom vynulovaní zobrazuje pôvodné množstvo. Klient po obnove načíta aktuálny súhrn, neprenesie starú odpoveď ako nový stav skladu.

Klient vyžaduje platný `status` z `GET .../summary` (`new`, `in_progress`, `paused`, `completed`, `cancelled`). Množstvá odovzdané navigáciou neautorizujú nové skeny pred týmto čítaním. Iba `new` a `in_progress` povoľujú úpravy. Načítanie aj replay sú viazané na aktuálnu reláciu, takže oneskorená odpoveď predchádzajúcej relácie nemôže znovu odomknúť dokončený príjem. Odchod z aktívnej relácie používa nové čítanie stavu; po chybe pozastavenia čítaním rozlíši skutočné zlyhanie od stratenej odpovede alebo súbežného dokončenia. Neistá odpoveď bez potvrdeného neaktívneho stavu neznamená úspešné pozastavenie.

Zámok relácie chráni súčet množstiev. Transakčný zámok UUID chráni aj súbežné použitie rovnakého ID v rôznych reláciách. `receiving_scan_requests` ukladá otlačok požiadavky, odpoveď a väzbu na `scan_events` v rovnakej transakcii ako množstvo. Klient pri neistej odpovedi zachová UUID aj payload a nesmie vygenerovať nové UUID iba kvôli retry. Načítanie stránky či reštart API nemaže uložené potvrdenia.

## SK Profi Bike PDF invoices

V Príjme, Faktúrach aj Dodávateľoch používa nahratie pôvodného textového PDF SK Profi Bike spoločný parser. `POST /invoices/upload` a kompatibilná cesta `POST /suppliers/sk-profi-bike/upload-invoice` volajú tú istú službu. Adaptér `sk_profi_bike_invoice.py` používa `pypdf`, overí dodávateľa, číslo, dátumy, poradie riadkov, množstvá, jednotkové ceny bez DPH a súhrn DPH. Podporuje viacstranové doklady s opakovanou jedno- alebo dvojriadkovou hlavičkou, zalomené názvy v stĺpci názvu a jednotky `Ks`, `Pár`, `Sada`, `Bal`. Množstvá zostávajú vo fakturovanej jednotke; balenia a páry sa nerozpočítavajú na jednotlivé kusy. Číslovanie strán, ak je prítomné, musí zodpovedať všetkým fyzickým stranám PDF v správnom poradí. Nečitateľná alebo chýbajúca strana sa nesmie potichu vynechať. Nepodporované, šifrované alebo naskenované PDF zostane v archíve so stavom nespracovaného dokladu. Príprava príjmu vyžaduje čitateľné textové PDF do 20 MB a 50 strán.

Voliteľný stĺpec `Zľava %` sa overí proti pôvodnej jednotkovej cene a čistému súčtu riadka. Do príjmu ide cena po zľave: fakturovaný čistý súčet delený množstvom, na štyri desatinné miesta. Rozpočítaná cena musí po vynásobení množstvom zachovať centový súčet riadka aj dokladu; nepodporovaná presnosť sa odmietne namiesto zmeny hodnoty príjmu. Výslovná 100 % zľava je známy nulový náklad, nie chýbajúca cena. Opakované SKU zostávajú samostatnými riadkami, pretože platená položka a bonus môžu mať rozdielnu cenu. DPH musí presne sedieť buď ako súčet zaokrúhlených daní riadkov, alebo ako zaokrúhlená daň zo základu za každú sadzbu; ľubovoľná centová tolerancia sa nepoužíva. Riadkové súčty, DPH aj celková fakturovaná suma sa vždy kontrolujú.

Ukladá pôvodné PDF, kanonické CSV `SCM;TITLE;QTY;PRICE;EAN` a index pre existujúci príjem. `PRICE` je nákupná cena bez DPH; konfigurácia používa `unit_price_source: "ex"`. Faktúra bez EAN má prázdny EAN, nie vymyslený kód. Existujúci produkt sa páruje dodávateľským aliasom alebo overeným EAN; nový vyžaduje prípravu karty s overeným kódom konkrétneho výrobku podľa politiky SKU. Skenovanie EAN vyžaduje už známu jednoznačnú identitu v Hube. Samotná prítomnosť produktu v katalógu ju nenahrádza.

Opakované nahratie rovnakého dokladu zachová existujúci stav a nevytvorí duplikát. Zmenený obsah pod rovnakým číslom skončí konfliktom. Nahratie nevytvára skladový pohyb ani nepotvrdzuje fyzické prevzatie. Historický doklad použitý na overenie musí zostať neprijatý, kým obsluha nepotvrdí skutočný príjem.

Syntetické testy overujú parser, viacstranové doklady vrátane poslednej strany iba so súhrnom, zľavy a bonusy, dve konvencie DPH, zachovanie zalomených názvov, odmietnutie poškodeného číslovania strán, ceny, súčty a opakovanie nahratia. Otlačok pôvodného formátu bez zliav sa nemení. Dňa 13. 10. 2026 bol lokálne overený pôvodný jednostranový aj nový štvorstranový dodávateľský doklad; ich obsah nie je súčasťou repozitára. `test_skp_stock_workflow_db.py` používa izolovanú PostgreSQL databázu pre spoločné SKU, SKP alias, opakovanie skenera/finalizácie a inventúrnu korekciu cez nemenné pohyby a FIFO. Nezapisuje do produkčného skladu.

## Migrácia a overenie

Pred spustením nového API treba zabaliť a vykonať `013_receiving_scan_requests.sql` cez `python -m inventory_hub.receiving_scan_migrate`.

Migrácia vytvorí tabuľku potvrdení skenov a rozšíri existujúci `receiving_lines.ean` z 20 na 255 znakov. PostgreSQL vyžaduje obnovu odvodeného stĺpca `line_fingerprint` aj známeho pohľadu `v_invoice_lines_detail` z migrácie 002. Oba sa obnovia v jednej transakcii; fingerprint zachová pôvodný výraz a pohľad skutočnú uloženú definíciu, vlastníka, oprávnenia tabuľky aj stĺpcov vrátane možnosti udeľovať práva, komentáre a voľby pohľadu. Nové predvolené granty nesmú rozšíriť pôvodné práva obnoveného pohľadu.

Nezmenia sa vstupné hodnoty riadkov, pohyby ani ceny. Žiadny `CASCADE` sa nepoužíva. Ďalší pohľad priamo nad EAN alebo nad `v_invoice_lines_detail` migráciu zastaví a celá transakcia sa vráti späť. Vlastné pravidlá, triggery, grantové reťazce od iných grantorov, predvolené hodnoty či bezpečnostné štítky na známom pohľade vyžadujú osobitnú kontrolu; migrácia ich nesmie zahodiť. Opakované spustenie je bezpečné. Pri oprave použiť postup vpred; tabuľku potvrdení nevymazávať, inak sa stratia dôkazy pre retry.

Regresie v `test_receiving_db.py` pokrývajú desať samostatných skenov, retry vrátane stavu po dokončení a resete, súbeh rovnakého UUID, konflikt payloadu, neočakávaný sken, zložené EAN, dve ceny rovnakého produktu a opätovnú kontrolu už priradených produktov. `test_product_identity.py` a `test_catalog_db.py` pokrývajú spoločný SKU, overené EAN, dodávateľský rozsah a konflikty importu. Databázové testy vyžadujú izolovanú lokálnu PostgreSQL databázu podľa `AGENTS.md`.

`frontend/tests/receiving-scan-ui.cjs` overuje reálnu stránku nad syntetickým API: frontu a opakovanie UUID, oba odchody z dokončeného/zrušeného/pozastaveného príjmu bez zápisu, zlyhanie pozastavenia aktívneho príjmu, súbežné dokončenie, stratenú odpoveď pozastavenia, neznámy stav a obnovu čakajúceho skenu po dokončení. Test nepoužíva produkčné doklady ani e-shopy a neoveruje rozloženie v reálnom prehliadači.

Rozšírenie z 13. 10. 2026 dopĺňa testy predvoleného zoznamu, zobrazeného EAN, šípok množstva a potvrdeného čiastočného/nulového dokončenia. `test_receiving_barcodes_db.py` overuje izoláciu dodávateľských kódov, konflikty, nezmenený zdroj faktúry a dokončenie iba skutočne prijatých množstiev vrátane opakovania. Rozšírenie nevyžaduje databázovú migráciu.


`test_receiving_migration_db.py` začína na skutočnej schéme 001 + 002 pred prvým spustením 013. Overuje zachovanie existujúceho riadka a fingerprintu, funkčný pohľad vrátane dlhého EAN, jeho vlastníka a oprávnení, bezpečné opakovanie migrácie a rollback pri oboch druhoch neznámej závislosti. Nevyhodnocuje prázdnu databázu ako dôkaz zachovania historických dát.

## Výber riadka a kontrola pred zaúčtovaním

Pri `scan_line_ambiguous` klient ponechá sken vo fronte a ponúkne konkrétne faktúrové riadky s cenou a množstvom. Iba dokázané odmietnutie pred zápisom dovoľuje doplniť `line_id`; po neistom výsledku sa opakuje rovnaké UUID a celý payload. Kým výber nie je vyriešený, nemožno príjem zaúčtovať. Pred úplným aj čiastočným zaúčtovaním je súhrn skladu, množstva, hodnoty a dôsledkov; neznáma nákupná cena zostáva neznáma. Archív dokladov a nahratie faktúry na príjem majú odlišné názvy a prepojenie. [Súvislosti](ux-audit-followup.md).

## Vyhľadanie faktúry pre sken

`GET /receiving/lookup?code=...` číta normalizované CSV a databázové príjemky. Používa presné dodávateľské alebo interné kódy a overené EAN kódy. Tú istú službu používa [zmiešaný príjem](mixed-receiving.md), ktorý podľa výsledku priradí sken alebo vyžiada výber. Nečitateľné faktúry hlási osobitne.

Doklad a stav príjemky sú vo Faktúrach. Odkaz z detailu otvorí existujúcu príjemku. Pozastavenú príjemku možno obnoviť tlačidlom **Pokračovať v príjme** priamo v jej detaile.
