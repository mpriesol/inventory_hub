# Inventúra skladu

V hlavnom menu otvorte **Inventúra**. Hub otvorí prebiehajúce počítanie. Ak žiadne neprebieha, zobrazí výber kariet a ich evidovaných fyzických množstiev. Starší report otvoríte z histórie. Každé počítanie patrí jednému skladu.

## Rozsah

- **Kontrolná – vybrané položky** načíta karty do náhľadu. Vyhľadajte a zaškrtnite ľubovoľné varianty. Výber zostáva zachovaný medzi stránkami a vyhľadávaniami.
- **Kontrolná – kategória** zobrazí karty kategórie. Začatie zahrnie celú zvolenú kategóriu vrátane kariet na ďalších stranách náhľadu.
- **Celý sklad** zachytí všetky fyzické karty so začatou evidenciou v zvolenom sklade. Pri počítaní možno pridať aj neočakávaný nález. Riadky s potvrdenou nulou sa zobrazia pri vyhľadaní alebo po započítaní.

Náhľad je určený na čítanie. Tlačidlom **Začať** sa uloží rozsah a východiskové fyzické množstvá vrátane rezervovanej a karanténnej zásoby. Pri cielenej kontrole sa ihneď zobrazia aj vybrané karty s nulou alebo s nepotvrdeným stavom (**?**). Sken mimo tohto výberu Hub odmietne. Report porovnáva výlučne zaradené položky.

## Vyhľadanie a sken

Pole **Vyhľadať položku** filtruje podľa slov v názve, SKU, ďalších evidovaných kódov a EAN vrátane alternatívnych EAN. Čítačka s klávesom Enter v ňom iba vyhľadáva. Pri zameraní tohto poľa sa zastaví aktívna kamera. V poli **EAN na započítanie** potvrďte kód klávesom Enter alebo tlačidlom **Pridať sken**. Každý nový sken cez toto pole alebo kameru pridá jednu skladovú jednotku. Viaceré jednoznačne spárované EAN tej istej karty sa sčítajú.

Panel poslednej napípanej položky aj riadok v zozname zobrazujú spočítané a očakávané množstvo a stav. Zelená označuje zhodu, oranžová rozdiel alebo nález na posúdenie. **Upraviť** nastavuje konečné množstvo. Pri neznámom EAN v celkovom počítaní možno doplniť názov, výrobcu, veľkosť, farbu a poznámku.

## Súhrn a rozpis

Pripnutá horná lišta, filtrované výsledky a rozpis podľa značky či kategórie používajú napríklad **1 prod / 3 var / 8 ks**. Každá metrika ráta rôzne lokálne materské produkty, príslušné skladové varianty a množstvo. Karta bez rodiny predstavuje jeden produkt s jedným predajným variantom. Viaceré predajné kanály tej istej karty počet nezvyšujú. Pokladňové zoskupenie v e-shope neurčuje lokálnu rodinu. Neidentifikovaný nález má iba množstvo. Metre, páry a balenia majú vlastné jednotky. Na menšej obrazovke možno lištu posúvať vodorovne.

**Obnoviť** znovu načíta uložený stav tej istej inventúry vrátane skenov kolegov. Zachová filtre a pôvodný referenčný stav. **Ukončiť inventúru** po potvrdení uzamkne počítanie a ponechá report dostupný na čítanie. Hub označí karty s pohybom od začiatku. Sklad sa upraví až samostatným prijatím schváleného náhľadu.

## Uloženie a súbeh

Migrácia 073 ukladá hlavičky, riadky a udalosti. Migrácia 074 dopĺňa rozsah, kľúč produktovej rodiny a vyhľadávacie kódy. Staršie inventúry zostávajú celoskladové. Pre ich známe riadky sa rodina a kódy doplnia z kariet dostupných pri migrácii. Pôvodné množstvá a udalosti ostávajú zachované. Nové inventúry zachytia identitu a rozsah pri začatí.

Identifikátor požiadavky umožňuje zopakovať začatie s rovnakým výberom, sken, úpravu aj uzavretie. Paralelné skeny sa sčítajú. Absolútna úprava kontroluje verziu riadka a uzavretie kontroluje verziu celej inventúry. Pri staršom stave sa zobrazí aktuálny výsledok.

## Rodiny a záverečný report

V zobrazení **Varianty podľa rodiča** sú karty tej istej rodiny za sebou. **Materské produkty** zobrazuje jeden rozbaliteľný riadok rodiny s počtom skladových variantov a množstvami v inventúre. Pri vyhľadaní jediného variantu zostáva viditeľný výsledok celej rodiny v rozsahu inventúry. Filter **Stav rodiča** hodnotí každú kartu. Chýbajúci kus vo veľkosti M a nadbytočný kus v XL sú rozdiel aj pri rovnakom súčte. Neoverená zásoba má vlastný stav.

Po ukončení možno vybrať zhody, chýbajúce množstvá, prebytky s kartou, nálezy bez karty a neoverené položky. **Exportovať CSV** aj **Vytlačiť zoznam** zahrnú všetky strany vybraného výsledku s názvom, rodičom, SKU, EAN, očakávaným a napočítaným množstvom a jednotkou. Neznámy nájdený EAN je nález. Ak podľa podkladu niečo chýba a skladová karta neexistuje, počas počítania použite **Zaznamenať chýbajúci tovar bez karty**. Zadajte názov, zdroj očakávania a kusy. Voliteľný EAN spojí nález s týmto podkladom. Taký záznam nevytvorí kartu ani fyzický pohyb.

**Denník počítania** zobrazuje poradové číslo, čas, obsluhu, SKU alebo skenovaný EAN, pôvodný a nový počet. Najnovší záznam je hore. Staršie záznamy sa dajú postupne načítať. Otvorený denník obnovuje najnovšiu stranu aj pri skenovaní kolegom. Opakovanie už prijatej požiadavky zachová jediný záznam.

## Prijatie do skladu

1. Ukončite počítanie a skontrolujte záverečný report. V kroku **Pripraviť náhľad zmien** rozhodnite, či výslovne potvrdzujete nulu aj pri nenapípaných položkách s kladnou evidenciou. Bez tohto výberu zostanú na riešenie. Karta bez potvrdenej zásoby môže dostať nulu iba na základe výslovného fyzického počtu.
2. Náhľad uvádza každý zápis, východiskové a cieľové množstvo, rozdiel, jednotku, začiatok evidencie a výnimky. Zmena skladu po začatí, chýbajúca identita, prekročené rezervácie a karanténa alebo nevyriešený prechod na FIFO sa uvedú medzi výnimkami. Pri prírastku bez doloženej ceny ostane nákupná cena neznáma.
3. Po kontrole zaškrtnite potvrdenie a zvoľte **Definitívne prijať inventúru**. Náhľad platí 30 minút. Predvolenú dvojkrokovú kontrolu môže vykonať tá istá obsluha. Ak pri príprave zvolíte druhého používateľa, prijatie musí potvrdiť iný osobný účet a ďalší náhľad túto požiadavku zachová.
4. Existujúci mechanizmus skladových opráv zaúčtuje uvedené rozdiely jednou transakciou prostredníctvom nemenných pohybov a FIFO. Zmena dotknutého skladu od náhľadu zruší celý pokus a vyžiada nový náhľad. Potvrdenie toho istého prijatia sa dá bezpečne zopakovať. Výsledok určí, kto inventúru prijal, ktoré pohyby vznikli a čo zostalo bez zápisu. Výnimky možno po preverení riešiť samostatnou kontrolou.

Migrácia 075 dopĺňa názov rodiny, doklad očakávania, poradie a množstvá udalostí a náhľady prijatia. Poradie predchádzajúcich skenov a ručných počtov sa doplní z uložených udalostí. Samotné nasadenie nezapisuje do zásob. [Skladové opravy a FIFO](stock-adjustments.md).
