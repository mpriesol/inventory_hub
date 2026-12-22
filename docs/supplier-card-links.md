# Dodávateľské kódy existujúcich skladových kariet

Implementované rozhranie umožňuje prepojiť existujúcu kartu Hubu s konkrétnou položkou uloženého dodávateľského katalógu, aj keď ich kódy nie sú rovnaké. Napríklad karta môže používať pôvodné SKU e-shopov a dodávateľ môže mať nový kód variantu. Prefix dodávateľa sa nestáva novým SKU už existujúcej karty. Prepojenie nepotrebuje prefix ani register značiek; pracuje s konkrétnymi databázovými ID a dodávateľským kódom.

## Postup obsluhy

V **Sklade** otvorte detail karty a dodávateľské prepojenie. Vyberte dodávateľa, vyhľadajte jeho položku podľa kódu, EAN alebo názvu a pripravte náhľad. Porovnajte obe strany: kód, názov, EAN a parametre konkrétneho variantu. Potvrďte iba položku, ktorá patrí tej istej fyzickej skladovej karte.

Uloženie pridá dodávateľský identifikátor v rozsahu zvoleného dodávateľa a väzbu na presnú katalógovú položku. Zachová interné ID, SKU, názov, skupinu, predajné ceny, sklad, FIFO a existujúce väzby na e-shopy. Používa už uložený katalóg; neobnovuje feed ani neposiela požiadavky do e-shopov. Dostupnosť dodávateľa sa naďalej vyhodnocuje oddelene podľa čerstvosti jej pozorovania.

Ak karte chýba EAN, možno v tom istom náhľade výslovne zvoliť **Doplniť EAN od dodávateľa**. Náhľad ukáže presné overené kódy vybranej dodávateľskej položky. Potvrdenie ich doplní iba do prázdnej karty; existujúci EAN ani neoverený uložený čiarový kód neprepíše. Neplatné kódy sa nekopírujú a kód patriaci inej karte zápis zablokuje. Bez tejto voľby zostáva EAN zachovaný.

To isté funguje aj pri už uloženom dodávateľskom prepojení: v detaile prázdneho EAN použite **Doplniť od dodávateľa**, alebo pri existujúcej väzbe **Skontrolovať / doplniť EAN**. Netreba znovu vyhľadávať rovnakú dodávateľskú položku. Doplnenie sa spolu s prepojením zapíše v jednej transakcii, zvýši revíziu editora a zostane v histórii zmien karty. Ostatné ručné úpravy sa zachovajú. Výslovné potvrdenie môže doplniť aj predtým ručne vyprázdnený EAN.

Chýbajúci EAN alebo parameter je viditeľné upozornenie. Protichodný platný EAN, známa odlišná veľkosť/farba, neaktívny zdroj alebo vlastníctvo inej karty blokuje zápis. Existujúca iná väzba na toho istého dodávateľa sa týmto postupom neprepisuje. Podobný názov a podobné SKU pomáhajú nájsť kandidáta; samy nevytvárajú prepojenie.

Pri stratenej odpovedi obnovte výsledok uloženého náhľadu. Opakovanie tej istej potvrdenej operácie nepridá ďalší alias ani druhú väzbu. Ak sa identita medzi náhľadom a potvrdením zmení, pripravte nový náhľad po kontrole pôvodného výsledku.

## Preverenie zoznamu SKU

V **Dodávatelia → Pripravenosť dodávateľov → Overiť zoznam SKU** môže správca vložiť najviac 100 riadkov z tabuľky. Prvé dva stĺpce sú existujúce SKU Hubu a technický kód dodávateľa. Tretí stĺpec je voliteľný presný kód ponuky. Štvrtý je časť názvu modelu pre doplnkové hľadanie. Stĺpce oddeľte tabulátorom. Ak zadávate iba model, ponechajte tretí stĺpec prázdny.

Kontrola používa aktívne produktové katalógy z posledného dokončeného importu. Pri zhode EAN alebo presnom kóde zobrazí údaje oboch strán. Zhody podľa názvu alebo výrobného kódu slúžia len na dohľadanie konkrétnej ponuky. Pred výberom porovnajte značku, model, generáciu, veľkosť, farbu a balenie. Pri chýbajúcich parametroch použite samostatný doklad alebo presný variant z e-shopu. Rozpor EAN, iný vlastník, obsadená karta a nesúlad parametrov bránia uloženiu. Prázdny výsledok nepreukazuje ukončenie výroby.

Voľba doplnenia značky je predvolene vypnutá. Pre vybrané väzby môže zároveň doplniť prázdne pole značky z overenej ponuky s použitím názvu z registra. Rešpektuje ručne nastavené hodnoty a zapisuje revíziu editora aj históriu. Nevytvára karty, neprepisuje SKU ani EAN a nemení fyzický sklad, ceny, aktivitu či e-shopy.

Správcovský POST na `/api/supplier-card-links/stock-review` pri náhľade iba číta. Pri potvrdení znovu overí vybrané položky, najviac 50 v jednej transakcii. Zmena podkladov zneplatní výber. Odtlačok potvrdenia a výsledky sa ukladajú do `sync_log` pre opakovanie rovnakej požiadavky. Pri neistom výsledku najskôr znovu preverte SKU a uložené väzby v detaile. Aktuálny počet v súhrne získate jeho obnovením.

### Doplnenie značky bez dodávateľskej ponuky

V tom istom okne vyberte **Iba chýbajúce značky z xTreku (Atomer)**. Vložte jedno SKU na riadok a zvoľte **Preveriť značky**. Porovnajte názvy a výrobcu. Tlačidlo **Uložiť vybrané značky** doplní iba prázdne značky na vybraných aktívnych skladových kartách bez dodávateľskej väzby. Pri prepnutí režimu sa výber aj vstup vyčistia.

Kontrola používa úplný uložený export administrácie Atomera. Vyžaduje jednoznačnú predajnú položku, presné SKU a zhodný overený GTIN s jednoznačným vlastníkom v Hube. Pri variante sa kontroluje aj rodič. Značka môže pochádzať z rodiča, ak ju variant nemá. Konflikt, ručná úprava značky či zmena podkladov bránia zápisu. Ukladá sa revízia, audit a odkaz na zdroj. Bez úpravy väzieb, skladových pohybov, cien, identifikátorov alebo e-shopov.

API používa na rovnakej administrátorskej ceste samostatný režim `brands_only=true` s hodnotou `supplier=atomer`, bez kódu ponuky, modelu či `fill_brand`. Náhľad aj potvrdenie majú limit 100 kariet. Potvrdenie kontroluje aj odtlačok exportu. Pri opakovaní už dokončenej dávky sa vráti jej uložený výsledok.

## Kódy Northfinderu pre príjem

Správca môže v **Nastavenia → Dostupnosť → Northfinder → Dodávateľské kódy pre príjem** skontrolovať chýbajúce dodávateľské identifikátory aktuálnych skladových kariet. Náhľad používa jednoznačný GTIN z uloženého katalógu alebo faktúry, existujúce prepojenie na dodávateľskú položku a overené Northfinder PDF. Pri tovarovom riadku PDF môže Hub nájsť presné existujúce SKU z vytlačeného modelového kódu, zhodného číselného kódu farby a výslovne uvedenej veľkosti. Karta musí mať vlastný jednoznačný platný GTIN. Pri rozpore vlastníkov, GTIN alebo variantov zostane kód na kontrolu.

Náhľad číta `GET /api/supplier-availability/northfinder/links/identifier-preview`. Potvrdenie použije existujúci zápis overených kódov v dávkach najviac po 50. S `identifiers_only=true` sa ukladá iba dodávateľský identifikátor k aktuálnej aktívnej karte. Pri zhodnom GTIN sa názov farby Northfinderu porovná bez medzier, aby `darkblue` a `Dark blue` označovali tú istú farbu. Zachová sa pôvodný kód a EAN na faktúre. Zápis je idempotentný a príjem môže cez dodávateľský identifikátor nájsť príslušný riadok aj po skene EAN z karty.

## Upozornenia pri zakladaní kariet

[Príprava importu](product-imports.md) kontroluje existujúce karty pred uložením. Zobrazuje dôvod návrhu: zhodný platný EAN, presné SKU, dodávateľský identifikátor alebo podobný názov/SKU. Obsluha môže vybrať existujúcu kartu. Pri samotnej podobnosti môže výslovne potvrdiť, že ide o nový produkt; presný identifikačný konflikt tým nemožno obísť.

Voľba existujúcej karty sa uloží do prípravy. Samotné dodávateľské prepojenie vznikne až pri uložení do Hubu. Takto vybraný riadok slúži na prepojenie: neprepisuje existujúcu kartu a nevytvára produkt v e-shope. Ostatné nové riadky prípravy pokračujú pôvodným postupom. Kontrola platí aj pri automatickom uložení po AI; nevyhodnotený návrh potrebuje rozhodnutie obsluhy.

## Kontrakt a migrácia

Chránené API `/api/supplier-card-links` poskytuje vyhľadanie kandidátov, náhľad, načítanie výsledku a výslovné potvrdenie. Náhľad uchováva presnú dvojicu interných ID a kontrolný súčet identity. Zápis znovu overuje dodávateľský zdroj, aktuálnu kartu a vlastníctvo pod spoločným `IDENTITY_WRITE_LOCK`. Kontroly používajú existujúci resolver produktových identifikátorov. Aktuálne vlastníctvo vyplýva iba z dodávateľskej väzby a scoped aliasu; pôvod založenia ani historický návrh SKU neurčujú dnešného vlastníka. Migrácia 032 navyše chráni jednu dodávateľskú ponuku pred dvomi kartami databázovým unikátnym indexom.

Požiadavka náhľadu prijíma voliteľné `copy_supplier_eans` (predvolene `false`). Voľba a overené kódy sú súčasťou uloženého náhľadu; potvrdenie ich nemôže nahradiť iným zoznamom. Odpoveď `ean_adoption` vysvetľuje dostupnosť a plánované kódy, výsledok `copied_eans` potvrdzuje skutočne doplnené kódy. Opakovanie dokončeného potvrdenia vráti pôvodný výsledok bez ďalšieho identifikátora alebo auditu. Táto voľba nepotrebuje novú SQL migráciu a neaktivuje skladovú publikáciu.

Príprava importu má samostatné operácie `POST /api/product-imports/{id}/identity-review` a `POST /api/product-imports/{id}/identity-decisions`. Obidve používajú aktuálnu revíziu prípravy; rozhodnutie sa viaže na konkrétny skontrolovaný obsah. Uloženie kontrolu zopakuje v transakcii s produktovými zápismi.

Migrácia `028_supplier_card_links.sql` pridáva iba tabuľku náhľadov a výsledkov. Je zapojená do spoločného migračného spúšťača a API obrazu. Nezakladá obchodné väzby a nezapína skladové ani cenové zápisy. Pri návrate na kompatibilný starší kód ponechajte uložené výsledky; už potvrdené dodávateľské väzby sa revertom kódu nevrátia späť.

Testy používajú syntetické údaje a izolovaný localhost PostgreSQL `*_catalog_test`. Dokončenie testov alebo prítomnosť tlačidla nepotvrdzuje prepojenie konkrétnej produkčnej karty; to sa overuje samostatne v uloženom výsledku a detaile karty.
