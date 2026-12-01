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

**Obnoviť** znovu načíta uložený stav tej istej inventúry vrátane skenov kolegov. Zachová filtre a pôvodný referenčný stav. **Ukončiť inventúru** po potvrdení uzamkne počítanie a ponechá report dostupný na čítanie. Hub označí karty s pohybom od začiatku. Prípadné vyrovnanie zásob vykonáva obsluha samostatným skladovým pohybom.

## Uloženie a súbeh

Migrácia 073 ukladá hlavičky, riadky a udalosti. Migrácia 074 dopĺňa rozsah, kľúč produktovej rodiny a vyhľadávacie kódy. Staršie inventúry zostávajú celoskladové. Pre ich známe riadky sa rodina a kódy doplnia z kariet dostupných pri migrácii. Pôvodné množstvá a udalosti ostávajú zachované. Nové inventúry zachytia identitu a rozsah pri začatí.

Identifikátor požiadavky umožňuje zopakovať začatie s rovnakým výberom, sken, úpravu aj uzavretie. Paralelné skeny sa sčítajú. Absolútna úprava kontroluje verziu riadka a uzavretie kontroluje verziu celej inventúry. Pri staršom stave sa zobrazí aktuálny výsledok.
