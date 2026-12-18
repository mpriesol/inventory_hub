# Atomer: denný export dostupnosti

Na stránke **xTrek → Dostupnosť** tlačidlo **Obnoviť zobrazenie** načíta výsledok, ktorý už je v Hube. **Porovnať s Atomerom** stiahne podklady z nastaveného zdroja a vytvorí nový náhľad. Nové porovnanie je potrebné po zmene údajov v Atomeri. Výsledné CSV sa pripravuje samostatnou akciou.

Pre [pripravenosť dodávateľov](supplier-catalog.md#pripravenosť-dodávateľov) sa výrobca uchováva aj v zázname porovnania. Pri chýbajúcej značke sa môže použiť výrobca rodiča alebo jednoznačne identifikovanej karty. Zobrazenie starších skrytých položiek v prehľade nemení pravidlá čerstvosti dostupnosti.

## Počiatočný stav xTreku v Hube

V administrácii Atomeru otvorte Tovar a kategórie, zrušte filtre tlačidlom **Reset**, skontrolujte počet produktov a zvoľte **Exportovať všetko**. Súbor načítajte v **Nastavenia → Pripojenia → Atomer**. V **xTrek → Dostupnosť** vytvorte čerstvý náhľad a ako správca zvoľte **Prevziať dostupnosti z Atomeru do Hubu**. Ide o jednorazový lokálny zápis. V Hube sa pri každom zdrojovom kóde uloží pozorovaná dodacia doba a viditeľnosť. Prepojená skladová karta ukáže obchodnú dostupnosť xTreku ku dňu prevzatia.

Pri ďalšom porovnaní sa pôvodný stav neprepisuje výpočtom iba preto, že Hub už evidoval vlastné kusy. Nový pohyb, zmena rezervácie, relevantná zmena ponuky pri nulovej zásobe alebo ručná zmena dostupnosti obnovia výpočet dotknutého variantu. Predchádzajúce CSV zostanú v histórii. Overovanie doručenia po prevzatí pracuje s novšími CSV.

Počiatočné fyzické počty sa preberajú samostatne cez **xTrek → Zásoby** zo skladových kariet fakturačného skladu podľa postupu nižšie. Katalógový súbor nemôže meniť fyzické zásoby. Záznam o prevzatí dostupností odkazuje na použitý hromadný skladový import, keď má výsledky všetkých častí.

Stránka `/xtrek/availability` pripravuje CSV pre **ručný import do katalógu pôvodného Atomeru xTrek**. Samotné vytvorenie súboru je oddelené od priameho odoslania do Atomeru. Technický kód `xtrek` a jeho existujúce Upgates pripojenie zostávajú zachované.

## Prevzatie počtov z fakturačného skladu xTrek

Na stránke **xTrek → Zásoby** môžete pri načítanom exporte zvoliť **Porovnať všetky značky z tohto exportu**. Hub znova vyhodnotí uložené riadky pre ten istý fyzický sklad, aj keď pôvodný náhľad zahŕňal jediného dodávateľa. Dátum exportu a kontrolný súčet ostávajú súčasťou dokladu. Skontrolujte počet navrhovaných zmien a potvrďte prevzatie. Hub uloží rozdiel ako skladovú opravu alebo založí evidenciu so začiatočným stavom. Záporný stav má cieľ nula. Chýbajúci riadok nemá cieľový počet. Nejednoznačný kód, materský produkt a nekompatibilná jednotka majú v náhľade vlastný dôvod. Rozsah priebežného prenosu sa tým nerozšíri.

`POST /api/atomer-inventory/runs/{id}/all-linked` vytvorí jeden opakovateľný náhľad nad pôvodným súborom. Zápis vykoná existujúce potvrdenie častí náhľadu. Priebežný prenos prijíma iba pôvodný profil dodávateľa.

V **Nastavenia → Pripojenia → Atomer** správca nastaví konkrétneho dodávateľa, sklad v Hube a presný názov externého skladu. Pre xTrek otvor v Atomer Extranete **Fakturácia → Sklad → Zoznam skladových kariet → Exportovať do Excelu**. Podklad so záhlavím `Katalógové číslo`, `Názov`, `Sklad`, `Počet`, `Merná jednotka` je odlišný od počtu kusov v katalógu e-shopu. Aktuálny export XLSX aj CSV s týmto záhlavím možno nahrať do Hubu. Over čas vytvorenia exportu. Pri názve z natívneho exportu ho formulár predvyplní v bratislavskom čase. [Oficiálny návod k fakturačnému skladu](https://help.atomer.com/e-shop/objednavky/skladovy-system/).

Profil je predvolene vypnutý a jeden profil má rozsah jedného dodávateľa. Aktívne karty sa zahrnú podľa väzby na dodávateľa alebo výslovne povolenej značky. Pre kartu bez značky a dodávateľa možno overiť rozsah z názvu v exporte vo formáte `Značka | Názov`. Kód z výkazu sa musí presne zhodovať s kódom v prepojení xTrek alebo s evidovaným SKU tej istej karty, ktorá má jednoznačné prepojenie xTrek bez prepočtu predajných balení. Hub preverí aj zhodu s lokálnou identitou a existujúce dodávateľské väzby. Každý samostatný produkt a variant sa rieši podľa presného katalógového čísla, jednoznačne registrovaného aliasu alebo presného kódu dodávateľa v tomto rozsahu. Cudzí sklad, dvojznačná identita, duplicitný riadok a nesúlad jednotiek sa vynechajú. Záporný počet sa v náhľade prevedie na nulu a pôvodná hodnota ostane viditeľná. Chýbajúci počet sa vynechá.

Náhľad ukáže pôvodný stav Hubu, export aj navrhovaný počet. Potvrdenie prevezme počty vrátane už evidovaných zásob cez existujúce skladové opravy a FIFO. Pôvodné pohyby ani vrstvy neprepisuje. Kladný rozdiel s nedoloženým nákladom má neznámu nákupnú cenu. Rezervácie a karanténa sú chránené. Pri pohybe novšom než export alebo zmene karty či skladu od náhľadu sa riadok zastaví. Následná inventúra používa bežný prepočet na skladovej karte. Príjem pokračuje od prevzatého množstva obvyklým spôsobom.

Pri profile s povolenou značkou sa neprepojený riadok s inou výslovne uvedenou značkou v tvare `Značka | Názov` zobrazí ako **Mimo dodávateľa** v zobrazení **Všetky riadky skladu**. Existujúca overená dodávateľská väzba, konflikt identity aj neznáma značka sa naďalej posudzujú. Ak je neprepojený kód evidovaný iba ako rodič aktívneho variantu xTrek, náhľad vyžiada určenie fyzického variantu podľa EAN. Rodičovský počet sa variantom nepriradí automaticky. Po úprave kariet vytvor nový náhľad.

Pri jednorazovom prevzatí všetkých značiek môže skladový export uvádzať kód rodiny a pritom presným názvom určiť variant. Hub použije iba čerstvý úplný katalóg, v ktorom sa názov líši od názvu rodiča a jednoznačne označuje jedného potomka. Vyžaduje jedinečný platný EAN aj zhodnú aktívnu väzbu variantu vrátane kódu a rodiča. Pri opakovanom nároku na tú istú kartu ostáva fyzický pohyb zablokovaný.

Pri starom kóde variantu s výslovne povolenou značkou môže náhľad použiť už načítaný katalógový zdroj Atomeru z posledných 24 hodín. Vyžaduje presný kód, jedinečný platný EAN, zhodný kód rodiča v aktívnej variantovej väzbe xTrek a jednu skladovú kartu bez prepočtu balenia. Pri potvrdení prevzatia Hub dôkaz znova vyhodnotí. Existujúce SKU, karty ani väzby do e-shopov sa nemenia.

API `/api/atomer-inventory` poskytuje nastavenia, revízne profily, načítanie exportu, stránkovaný náhľad a potvrdenie častí behu. Každá časť transakčne uloží výsledok pre opakovanie tej istej požiadavky. V jednej časti možno nezávisle vykonať jednoznačné riadky aj pri chybe iného riadka. Náhľad a nastavenie nevytvárajú skladové pohyby. Zaúčtovanie vyžaduje správcu a presný náhľad, ktorý používa export z posledných 24 hodín. Migrácia `067_atomer_inventory.sql` pridáva uloženie profilov, náhľadov a výsledkov.

## Priebežný prenos s fakturačným skladom

V sekcii **Automatický prenos s fakturačným skladom** správca uloží prístup do All4Net Extranetu, vyberie dodávateľa a zadá ID skladu z jeho odkazu. Na prvé spustenie použije uložený náhľad XLSX ako podklad pre identitu kariet. **Porovnať aktuálne stavy** načíta živé skladové karty z Extranetu a vytvorí rozsah z presných zhodných kódov, jednotiek a potvrdených fyzických množstiev. Dajú sa vybrať konkrétne kódy pre pilot. Po potvrdení worker začne od posledného existujúceho dokladu a od posledného pohybu každej zvolenej karty Hubu. Tým nevznikne spätné účtovanie starších dokladov.

Z nového zaúčtovaného príjmového pohybu s doloženou nákupnou cenou vytvorí jednu príjemku v tom istom fakturačnom sklade. Má jedinečnú referenciu a množstvo v jednotke karty. Pred odoslaním Hub uloží stav pokusu. Výsledok overí spätným načítaním dokladu a kontrolou referencie, skladu, kódu, jednotky a množstva. Neisté odoslanie sa preveruje podľa pôvodnej referencie. Nájdený doklad potvrdí už vykonaný zápis. Ak sa doklad zatiaľ nenašiel, pôvodný pokus ostáva na kontrolu bez automatického druhého odoslania.

Výdajku číta worker z jednotlivých pohybov natívneho dokladu. Presný pohyb účtuje raz cez existujúce FIFO vrstvy. Ak na tej istej karte už vznikol ďalší lokálny fyzický úbytok, vyžiada kontrolu pred ďalším zápisom. Zabraňuje tým dvojitému odpočtu predaja. Zásah mimo príjmu alebo výdajky, zmena identity, nesúlad jednotiek či nedostatok voľnej zásoby vyžadujú zosúladenie dotknutého produktu. Stav objednávky alebo katalógová hodnota sa nepoužívajú ako dôkaz výdajky. [Skladové doklady Atomeru](https://help.atomer.com/e-shop/objednavky/skladovy-system/).

**Prejsť do režimu Iba Hub** zastaví nové prevzatia a odosielania pre dodávateľa. Príjem, výdaj a inventúra v Hube pokračujú aj pri výpadku alebo odstavení Extranetu. Ak už Hub prevzal príjemku na odoslanie, môže ešte dobehnúť a výsledok ostane v histórii. Opätovné zapnutie vyžaduje nový náhľad zhodných stavov. Tabuľka po prepnutí stále ukazuje posledné doklady a prípadný neistý výsledok.

Migrácia `068_atomer_warehouse_sync.sql` pridáva schválený rozsah a denník pohybov. Nasadenie spúšťa kontrolu nastavení v Hube. Až zapnutý profil s uloženým prístupom kontaktuje Extranet na pozadí. Chránené API v `/api/atomer-inventory/automation` poskytuje stav, porovnanie pred spustením, uloženie prístupu a režim Iba Hub. Produkčný pilot potrebuje schválený prvý príjem alebo vyhradené testovacie karty.

## Zdroj a pokrytie

Správca zadá buyers XML do osobitnej súkromnej konfigurácie `shops/xtrek/config.json`, vetva `atomer_availability.export_url`. Voliteľné `admin_export_url` dopĺňa plný administratívny CSV export. URL sa cez API nevydávajú; prehliadač dostáva iba príznak nakonfigurovania. Žiadna adresa s privátnym kľúčom nie je predvoľbou v Gite.

Buyers parser používa presné `PRODUCT_ID`, `PARENT_ID`, `MANUFACTURER`, `EAN`, `PRODUCT_NAME`, `MAIN_IMAGE`, `AVAILABILITY` a `VISIBILITY`. Nepoužíva `COUNT_ON_STOCK` ako vlastnú zásobu. Každý nový náhľad stiahne zdroj znovu; to nie je dôkaz, že Atomer práve nanovo vygeneroval obsah. Porovnáva sa zdroj s aktuálnym Hubom, nikdy predchádzajúce CSV s Hubom. Nevyskytujúci sa produkt sa nepovažuje za skrytý, nulový ani odstránený.

### Kde vziať zoznam produktov xTreku

V **xTrek → Dostupnosť** otvorí upozornenie **Ako načítať zoznam produktov** priamo v aktuálnom príjme. Ide o katalóg e-shopu s viditeľnosťou rodín a variantov a so stĺpcom Dodacia doba. Fyzické kusy sa naďalej preberajú osobitne z fakturačného skladu.

1. Otvorte [E-shop → Tovar a kategórie v Atomeri](https://www.atomer.com/admin/index.php?modul=eshop-tovar-kategorie).
2. Pod zoznamom vyberte **Exportovať všetko**. Nad zoznamom sa objaví **Stiahnuť súbor**. CSV nájdete v stiahnutých súboroch prehliadača.
3. Správca Hubu vyberie CSV v tom istom okne. Pri úplnom zozname vrátane skrytých položiek označí voľbu **Vybral som „Exportovať všetko“** a klikne na **Nahrať CSV a obnoviť náhľad**. Nový náhľad zachová konkrétny príjem. Pri nejednoznačných kódoch môže spracovať overiteľné riadky čiastočného zdroja. Obsluha bez práva meniť spoločný podklad vidí postup aj komu súbor odovzdať.

Ak správca uloží priamu adresu CSV v **Nastavenia → Pripojenia → Atomer**, Hub pri ručnom aj naplánovanom náhľade zoznam sám stiahne. V upozornení sa vtedy ponúkne **Načítať zoznam z Atomeru**. Uložený odkaz musí vracať samotný súbor. Odkaz na prihlasovaciu stránku na tento účel nefunguje. Na prácu s lokálnym súborom možno priamu adresu vypnúť. [Postup exportu v Atomeri](https://podpora.shoptet.sk/prevod-dat-z-atomeru-do-shoptetu/#export-produktov-z-atomeru).

Administratívny export môže byť UTF-8 alebo CP1250; duplicitné nesúvisiace charakteristiky neprekážajú. Používa existujúci parser a katalógové číslo. Očakáva `Kat. číslo`, `Kat. číslo rodiča`, `Interné číslo`, `Viditeľný`, `Názov tovaru`, `Dodacia doba` a ideálne `EAN kód` a `Obrázky`. Zdroj musí obsahovať aj materské riadky. Voľbu **celý katalóg** treba zvoliť iba pri exporte vrátane skrytých produktov a variantov. Hub cez existujúci index overí aj referencie rodičov interným ID; v CSV zachová presnú pôvodnú rodičovskú bunku. Historické rodiče bez adresovateľného katalógového čísla a rozdielne raw spellings zostanú blokované, bez náhrady SKU interným ID. Neplatné/quarantined riadky bránia prijatiu zdroja ako celého katalógu. Hub skontroluje existenciu rodičov; sám nedokáže dokázať úplnosť externého katalógu. Náhľad uvádza aj počet blokovaných zdrojových riadkov; úplný katalóg neznamená, že každý jeho riadok možno bezpečne exportovať. Aktuálne administratívne obchodné hodnoty majú prednosť pred periodickým buyers súborom; rozpor EAN ostáva blokovaný.

CSV možno aj nahrať cez `POST /api/atomer-availability/source/admin`; uloží sa súkromne v PostgreSQL. Nahratý podklad je použiteľný 24 hodín. Starší podklad sa na stav dostupnosti/viditeľnosti nepoužije a výsledok uvedie upozornenie. Automaticky stiahnutý admin export má prednosť. Prázdna hodnota `admin_export_url` odstráni toto voliteľné napojenie; prázdne `feed_url` zachová buyers URL.

Kontrola dodaného buyers zdroja 16. 11. 2026 našla 13 314 riadkov a hodnotu viditeľnosti 1 pri každom. Väčšina rodičov nemala vlastný riadok. Je to pozorovanie konkrétneho zdroja, nie dôkaz úplnosti alebo všeobecná vlastnosť každého buyers exportu. Bez plného administratívneho zdroja náhľad explicitne oznamuje neoverené pokrytie skrytých produktov a viditeľnosti chýbajúcich rodičov. Rodič sa zobrazí ako kontext, ale nevymyslí sa jeho stav a neexportuje sa zápis na neoverený kód.

## Výpočet a manuálna kontrola

**Kontrola importu CSV** zobrazuje rozdiel medzi skutočne vyexportovanou hodnotou a neskorším zoznamom produktov z Atomeru. Pri položke nájdete dátum CSV, konkrétnu dodaciu dobu alebo viditeľnosť a prepojenú skladovú kartu. Materský produkt môže byť zobrazený iba kvôli zoskupeniu variantov. **Skontrolovať import CSV** otvorí postup na kontrolu importnej úlohy v Atomeri a nové porovnanie po jej dokončení. Jeden import môžete overiť pre všetky jeho položky naraz. Odkazy pri chybných kódoch a pri neoverenom sklade dodávateľa otvárajú príslušný filtrovaný zoznam.

Párovanie používa spoločný resolver presného SKU, historických aliasov a overených GTIN. Nejednoznačné kódy, konflikty EAN, poškodené identity a duplicitné zdrojové kódy zostávajú uvedené s dôvodom. Blokovaný riadok nebráni exportu ostatných overených riadkov. Servisné položky a predajné balenia bez Atomer väzby na potvrdený prevodný faktor sa neexportujú.

Dostupná vlastná zásoba je potvrdený stav konkrétneho zvoleného skladu mínus rezervácie mínus karanténa. Neoverený stav nie je nula. Ak po potvrdení nulovej inventúry vznikne kladný zostatok bez doloženého pohybu po začiatku evidencie, Hub ho nezaradí do množstevného CSV ani z neho nenavrhne SKLADOM. Ak vlastná zásoba nie je potvrdená, automatický návrh ostáva blokovaný. Výslovná ručná voľba alebo existujúci override skladovej karty môže určiť obchodnú dostupnosť/viditeľnosť aj bez potvrdeného množstva; nikdy tým nepotvrdí fyzickú zásobu. Pri kladnej vlastnej zásobe je návrh `SKLADOM` a viditeľnosť 1, vrátane overeného skrytého rodiča. Pri potvrdenej nule sa použije čerstvá spoločná projekcia dostupnosti dodávateľa. Čerstvé potvrdenie nedostupnosti používa `overíme`. Chýbajúca väzba, neznámy údaj, staré pozorovanie alebo chyba zdroja zachová aktuálnu hodnotu Atomeru a zobrazí presný stav/dôvod dodávateľskej projekcie; sama nevytvorí zmenu na `overíme`. Takéto upozornenie nebráni výslovnej ručnej voľbe dostupnosti. Pri Northfinderi sa pri potvrdenej vlastnej nule uplatní aj odporúčaná viditeľnosť z čerstvého zdroja. Doložené kladné množstvo sprístupní predajnú položku a jej overeného rodiča, výslovne potvrdená dodávateľská nula skryje konkrétny variant alebo samostatný produkt. Chýbajúci alebo starý údaj túto voľbu nevyvolá. Ručný override má prednosť.

Náhľad ukazuje zdrojovú hodnotu a návrh pre konkrétne kódy a varianty. Predvolene ručná dostupnosť a viditeľnosť platia **iba pre tento export**. Voľba **aplikovať na každý export** uloží pri finálnom vytvorení CSV ručný override na skladovej karte cez spoločnú službu číselníkov. Platí pre ďalšie denné exporty; samotná úprava náhľadu kartu nemení. Ukladá sa autor, čas a revízia; zrušenie začiarknutia v novom náhľade nevymaže starší override karty. Ten sa odstráni výslovne na karte. Rodič bez vlastnej skladovej identity má iba úpravu konkrétneho CSV. Zmeny vylúčeného riadka sa do karty neuložia. Dostupnosti na ručný výber pochádzajú z databázového číselníka v nastaveniach; hodnoty zdroja zostávajú viditeľné a vo filtroch, ale neimportujú sa automaticky ako nové možnosti. Technický konflikt sa nedá prekryť manuálnym textom. Pred exportom sa opäť načíta identita, potvrdená zásoba a dodávateľské podklady; ich zmena vyžaduje nový náhľad. Náhľad na export platí 30 minút. Už vytvorený CSV je nemenný a zostáva dostupný aj po vypršaní náhľadu.

Editácia a história hotových CSV sú oddelené. Náhľad podporuje vyhľadávanie bez diakritiky, filtre typu riadka, stavu, aktuálnej a navrhovanej viditeľnosti/dostupnosti, zahrnutia do exportu a ručných override. Triedenie zachová rodiny s rodičom nad variantmi. **Zahrnúť do exportu** je nezávislé od **viditeľný v e-shope**; vylúčený riadok sa len vynechá z CSV, neskryje sa. Súhrn odlišuje všetky rozdiely od skutočne zahrnutých zmien.

Hromadný výber sa vyhodnotí na serveri proti celému filtrovanému náhľadu, aj nad 5 000 riadkov. Rodičia pridaní len ako kontext sa automaticky nevyberú. Blokované/neoverené identity sa preskočia s počtom; žiadny hromadný prepínač neodstráni technický konflikt. Každá úprava má UUID, očakávanú revíziu a uložený výsledok pre obnovu pri stratenej odpovedi. Ručné rozhodnutia sú uložené v náhľade a prežijú stránkovanie. Denný medzistav ani hotové CSV sa týmto API nedajú upravovať.

Upozornenia patria ku konkrétnemu zdrojovému náhľadu. Oprava podkladov sa prejaví po načítaní čerstvého zdroja; historické CSV zachová svoje pôvodné upozornenia. Výslovná ručná voľba dostupnosti rieši upozornenie neznámeho dodávateľského údaja v aktuálnom náhľade, nie chybu externého zdroja.

Príjem prechádza na tú istú stránku s `?receiving_batch=<uuid>`. Backend z dokončenej dávky príjmu získa sklad a skutočné prijaté ID kariet. Browser nemôže svojvoľne zmeniť rozsah tejto dávky. Produkty neprítomné v zdroji sú explicitne hlásené; nevytvárajú sa automaticky.

## Počet kusov po príjme

Na stránke dokončeného príjmu otvor **Atomer CSV**. Prijaté položky sa zobrazia hneď z Hubu. Prvý návrh použije posledný uložený katalóg xTreku pre aktuálnu konfiguráciu. Nad tabuľkou je čas posledného stiahnutia a pri staršom náhľade aj čas použitého exportu. **Načítať nový export z xTreku** je samostatná akcia. Ak ešte žiadny zdroj nie je uložený, tabuľka ukáže prijatý tovar a stav párovania až do prvého stiahnutia. Z uloženého zdroja sa dá návrh prepočítať znova. Platnosť zdroja na vytvorenie CSV zostáva 30 minút od načítania. Starší zdroj je použiteľný na náhľad.

Predvolená tabuľka zobrazuje prijaté varianty aj vtedy, keď sa ich dostupnosť alebo viditeľnosť nemení. Materský produkt sa v nej zobrazí, ak má navrhnutú vlastnú zmenu. Súhrn rozlišuje prijaté množstvo, počet riadkov v množstevnom CSV a počet zmien dostupnosti či viditeľnosti. Pri každej prijatej karte sa použije aktuálny počet voľný na predaj po odpočítaní rezervácií a karantény. Pre množstvá sa používa sklad uvedený v nastaveniach Atomeru, prípadne aktívny predvolený sklad. Pod tabuľkou možno rozbaliť objednávky a postup importu.

Samostatné množstevné CSV používa stĺpce **Katalógové číslo**, **Katalógové číslo rodiča** a **Počet kusov**. Pre Atomer nastav profil na aktualizáciu počtu kusov existujúcich variantov/samostatných produktov a ponechanie chýbajúcich riadkov bez zmeny. Použi absolútne množstvá. Súbor zahŕňa aj zvolené položky, ktoré už v Atomeri majú štítok SKLADOM. Rodičovské riadky sú len kontext a dve rôzne kódovania toho istého fyzického tovaru zostanú pri výstupe množstva blokované. Chýbajúci alebo nepotvrdený zostatok sa nedoplní odhadom z buyers XML. Pred vytvorením súboru Hub znova porovná skladové množstvá, väzby a rozsah s náhľadom. Pri zmene treba čerstvý náhľad.

**Dve dávky s objednávkou medzi nimi.** Po prijatí troch kusov je v súbore 3. Ak je jeden kus medzitým rezervovaný v Hube na predaj cez Atomer a následne pribudnú ďalšie dva kusy, nový súbor obsahuje 4. Nahráva sa iba dohodnutý výsledný stav. Zmenšenie čísla v buyers/Heureka feede samo osebe nepredstavuje zaevidovaný predaj či rezerváciu.

Pre ručný import počtov použi toto poradie:

1. Zastav nové objednávky, pokladničné predaje a úpravy zásob pre dotknuté varianty na všetkých spoločných kanáloch. Pozastavenie samotného workera v Hube predaj nezastaví.
2. Otvor [E-shop → Objednávky v administrácii Atomeru](https://www.atomer.com/admin/index.php?modul=eshop-objednavky) a označ objednávky zmenené od poslednej kontroly vrátane otvorených a stornovaných. Pod zoznamom vyber „označené objednávky“ → „exportovať do XML“ alebo export CSV v UTF-8. Stiahnutý súbor nájdeš v prehliadači cez Ctrl+J. Pri nastavenom čítaní objednávok môže správca použiť aj XML pripravené priamo v Hube. Podľa čísla objednávky, jej riadka a kódu variantu porovnaj s už evidovanými rezerváciami a výdajmi. Zaznamenaj tiež predaje z predajne. Už zaznamenaný výdaj sa znovu neodpočítava. Ak už kus fyzicky odišiel a v Hube stav nesedí, existujúca [oprava skladu podľa skutočného prepočtu](stock-adjustments.md) umožní uviesť pôvodnú objednávku ako referenciu. Nevybavená objednávka potrebuje rezerváciu. Ak ju nevieš v Hube doložiť alebo nevieš predaj počas importu pozastaviť, vynechaj daný variant z množstevného súboru.
3. Z aktuálneho náhľadu stiahni množstevné CSV po potvrdení zosúladenia a pozastavenia. Nechaj obmedzenie v platnosti až po spracovanie importu v Atomeri. Over výsledný počet podľa katalógového čísla a obnovenie predaja. Pri nejasnom výsledku najprv over stav variantu; starý stiahnutý súbor po ďalšom predaji alebo príjme nepoužívaj.

Nová snímka môže obsahovať tú istú objednávku po zmene. V natívnom XML je číslo objednávky, jej stav a pod položkami katalógový kód, EAN a počet. Dátum poslednej zmeny stavu spoľahlivo označuje iba zmenu stavu. Samostatný identifikátor riadka ani čas úpravy množstva sa v overenom formáte neuvádza. Automatické zaúčtovanie vyžaduje porovnať verzie objednávky po variantoch a zmapovať konkrétne stavy xTreku na rezerváciu, uvoľnenie a výdaj. Potvrdené pohyby musia používať existujúci sklad a FIFO. Pri vratke je potrebné aj fyzické prevzatie. Bez overeného zdroja objednávok ponechá automatický denný job správu fyzických kusov na ručnom zosúladení.

## Objednávky xTrek pred importom a po ňom

Správca nastaví prístup v **Nastavenia → Pripojenia → Atomer → Prístup k objednávkam**. Ručné stiahnutie je na **xTrek → Objednávky**. Hub otvorí administráciu ako obsluha, vyberie rozsah podľa **dátumu poslednej zmeny** a vyžiada si bežný XML export označených objednávok. Dnešný deň sa počíta v časovom pásme Bratislavy. Zahŕňa aj staršiu objednávku upravenú počas dnešného dňa. V prípade výpadku sa pri najbližšej kontrole od posledného úspechu zopakuje aj hraničný deň.

- **Dnes** slúži na jednorazovú kontrolu. Pre priebežnú evidenciu zapni denné načítavanie. Pri načítaní čerstvého exportu xTreku pre príjem sa so zapnutou automatikou vyžiada aj kontrola pred importom. Pri výpočte z uloženého katalógu možno kontrolu objednávok spustiť samostatne pod tabuľkou.
- Po dokončení ručného importu CSV v Atomeri môžeš v náhľade zopakovať kontrolu. Tým zachytíš objednávky upravené počas importu. Dokončenie ručného importu potvrdzuje obsluha.
- V histórii vidíš obdobie, výsledok a počet objednávok. Pri stiahnutí Hub porovná čísla objednávok v XML s výberom z administrácie. Obsluha môže skontrolovať stav objednávky, katalógový kód, dostupný EAN a počet priamo v Hube. Originál s osobnými údajmi je dostupný iba správcovi počas siedmich dní. Pri kontrole ďalšieho výdaja porovnaj číslo objednávky, stav a konkrétny variant s evidenciou v Hube, aj keď sa rovnaká objednávka objaví vo viacerých exportoch.
- Pri odmietnutom prihlásení otvor **Nastaviť pripojenie**. Po kontrole prístupu správca obnoví sťahovanie. Pri prerušení alebo nerozpoznanej stránke je obnovenie dostupné priamo pri poslednom pokuse. **Povoliť ručné stiahnutie** ponechá denné sťahovanie vypnuté.
- Rozhranie Atomeru zobrazuje voľbu `exportovať do XML...`. Hub vyžaduje presnú natívnu akciu XML a kontroluje výber objednávok v prijatom súbore. Pri chybe ukáže príčinu a ponechá čas posledného úspešného stiahnutia.

Po kontrole po importe môžeš porovnať výsledok s poslednou skoršou úspešnou kontrolou pred importom toho istého príjmového náhľadu. Porovnanie ukáže zmenený stav alebo množstvo a prvý výskyt objednávky. Keď objednávka v druhom časovom výbere chýba, obsluha overí jej stav v Atomeri. V overenej stornovanej objednávke zostali pôvodné riadky s kladným množstvom.

Objednávkové API má vlastnú cestu `/api/atomer-order-exports`. Nastavenia sa čítajú z `GET /settings`. Správca môže zmeniť plánovanie cez `PUT /settings` a uložiť prístup cez `PUT /credentials`. Nový export sa žiada cez `POST /runs` s vlastným `request_id`. V histórii môže obsluha zobraziť položky cez `GET /runs/{id}/items`, filtrovať podľa presného katalógového kódu alebo čísla objednávky (`order_number`) a porovnať kontroly príjmu cez `GET /runs/{id}/comparison`. Hľadanie pracuje s uloženým exportom. Originál je dostupný cez `GET /runs/{id}/original` v správcovskej relácii.

## CSV a denný beh

Súbor používa UTF-8 s BOM, oddeľovač `;`, úvodzovky pri všetkých poliach a zachováva pôvodné kódy. Obsahuje iba zmenené overené riadky:

| Stĺpec CSV | Mapovanie v Atomeri |
|---|---|
| Katalógové číslo | Katalógové číslo |
| Katalógové číslo rodiča | Katalógové číslo rodiča |
| Viditeľnosť | Viditeľnosť, hodnoty 0/1 |
| Dodacia doba | Text dostupnosti |

Importný profil musí aktualizovať existujúce produkty/varianty a len tieto polia. Nenastavujte tvorbu nových produktov, zmenu cien ani automatické skrytie tovarov chýbajúcich v CSV. Súbor neobsahuje fyzické počty kusov. Aj nulová delta vytvorí platný súbor s hlavičkou a nulovým počtom zmien. Stiahnutie alebo vytvorenie CSV nepotvrdzuje jeho import do Atomeru.

Po nastavení zdroja a zapnutí denného exportu worker vykoná jednu dávku každých 24 hodín. Prvý beh je naplánovaný ihneď. Manuálny náhľad alebo dokončený príjem používa rovnaké služby. PostgreSQL advisory lock zabráni súbežnému spracovaniu vo viacerých procesoch. Rozpracované čítanie možno po reštarte bezpečne obnoviť, pretože neobsahuje externý zápis. Pripravený automatický náhľad po reštarte pokračuje vytvorením CSV. Chyba zachová posledný úspešný súbor a bezpečný kód dôvodu.

Rozhranie sleduje denný beh až po hotové CSV alebo chybu; medzistav „Vytvára sa CSV“ je iba na čítanie, kým ručné náhľady vrátane príjmov zostávajú editovateľné.

CSV bajty sú uložené transakčne spolu s výsledkom a SHA-256 v PostgreSQL. Súbory staršie ako sedem dní sa odstránia iba ak existuje novší úspešný export; posledný úspešný CSV sa zachová aj pri dlhšom výpadku. Novšia verzia musí pokrývať celý katalóg alebo rovnaký rozsah; príjmový export nezmaže posledný export celého katalógu ani inej dávky. Audit náhľadu a výsledku ostáva zachovaný. Rozhranie pre download používa konkrétne UUID behu, autentifikáciu a `Cache-Control: no-store`.

### Pravidelný import do Atomeru pre Northfinder

Správca môže v nastaveniach Atomeru v Hube vydať osobitný čítací prístup pre profil xTrek. Po vydaní sa heslo zobrazí raz. V Hube zostane iba odtlačok a audit poslednej zmeny. Vydanie nového hesla okamžite zneplatní predošlé; vypnutie prístupu zablokuje odber. Nová inštalácia aj migrácia začínajú s prístupom vypnutým.

Pevná cesta na Hube je **`/api/atomer-feeds/northfinder/availability.csv`**. Používa HTTPS a HTTP Basic s menom `northfinder`. Do importného profilu v Atomeri zadaj jednorazovo získané prihlasovanie pre túto cestu. Ak formulár prijíma iba URL, musí jeho sťahovač podporovať HTTP Basic z údajov o používateľovi v HTTPS URL. Heslo nevkladaj do query parametra. Pred naplánovaním skontroluj náhľad na strane Atomeru. Ak profil Basic nepodporuje, použi ručné stiahnutie a nahratie CSV.

Odber poskytuje iba viditeľnosť a dodaciu dobu pre presné katalógové čísla Northfinder. Hub používa konkrétny variant s preukázanou identitou a značkou v Hube aj v obchodnom zdroji. Pri chýbajúcej značke na karte akceptuje aktívnu dodávateľskú väzbu na Northfinder. Ak buyers XML uvádza presné číslo rodiča iba na variante, Hub môže upraviť už viditeľný, jednoznačne spárovaný variant s doloženou značkou. V CSV je iba riadok variantu s touto rodičovskou referenciou. Odkrytie skrytého variantu vyžadujúce overenie rodiča sa vynechá. Rozpor v skutočnom rodičovskom riadku alebo v značkách rodiny ju blokuje. Úplný administratívny CSV s rodičovskými riadkami a výrobcom dopĺňa pokrytie buyers XML. Zmena vytvorená ručne, príjmové množstvá, ostatné značky a interné skladové údaje nie sú v súbore pre tento profil. Pri overenom rozsahu bez rozdielov sa vráti iba hlavička.

Zapni denný beh v Hube. V univerzálnom importnom module Atomeru zvoľ aktualizáciu existujúceho tovaru podľa katalógových čísel, mapovanie viditeľnosti a dodacej doby, ponechanie vynechaných produktov bez zmeny a čas po spracovaní dennej dávky v Hube. Náhľad profilu over aj pre samostatnú položku a variant. Atomer uvádza, že pravidelné spúšťanie z URL spotrebúva kredit. [Oficiálny návod k importnému modulu](https://help.atomer.com/e-shop/e-shop-import-synchro/univerzalny-importno-sychronizacny-modul/).

Endpoint overí najnovší pokus o denný celokatalógový export, stav plánovača, vek zdroja (najviac 24 hodín), sklad, aktuálnosť konfigurácie a kontrolný súčet konkrétneho súboru. Ak posledný pokus zlyhal, ešte sa spracúva, zdroj zostarol alebo chýba preukázaný rozsah značky, vráti HTTP 503. Staršie úspešné súbory sú naďalej v bežnej histórii. Prístup na odber neumožňuje otvoriť históriu ani iné API Hubu. Implicitný týždenný archív zostáva súkromný. [Objednávky a sklad Atomeru](https://help.atomer.com/e-shop/objednavky/skladovy-system/).

## API a nasadenie

Všetky cesty začínajú `/api/atomer-availability` a vyžadujú operátora; konfigurácia a admin upload správcu.

- `POST /northfinder-feed/access`: iba správca, `expected_revision` a `enabled`. Zapnutie alebo rotácia vydá nové heslo len v odpovedi; pri nejasnom výsledku skontroluj revíziu cez `GET /options` a až potom podľa potreby explicitne otoč heslo. Odberaný GET s HTTP Basic je osobitná fixná cesta vyššie.
- `GET /options`, `POST /configure`: revízne nastavenia; zmena má vlastné `request_id` UUID. Rovnaký posledný request/payload je bezpečne obnoviteľný, zmenený payload alebo neplatná revízia skončí konfliktom.
- `POST /runs/{id}/receipt-quantities`: operátor dokončeného príjmu, telo `expected_revision`, `orders_reconciled:true`, `sales_paused:true`. Výstupom je samostatný množstevný súbor (UTF-8 s BOM a oddeľovačom `;`). Volanie možno pri stále aktuálnom náhľade zopakovať. Stiahnutie nepotvrdí externý import. Tento súbor sa neponúka na opakované sťahovanie v histórii.
- `POST /runs` prijíma `request_id`, voliteľné `warehouse_code`, `product_ids` alebo `receiving_batch_id`. S dokončeným príjmom možno poslať `use_saved_source: true`. Použije sa posledný uložený zdroj zodpovedajúci konfigurácii. Jeho čas poskytuje `GET /options` ako `saved_source_at`. ID behu je request UUID. Rovnaký request sa znovu nezaradí.
- `GET /runs?receiving_batch_id=<uuid>` vráti históriu príjmu. `GET /runs/{id}?view=receipt` vráti varianty a samostatné produkty vrátane riadkov bez zmien a prípadné zmenené materské produkty.
- `GET /runs`, `GET /runs/{id}?offset=0&limit=100&view=all`: história, stav, paginované riadky, databázový číselník možností, súhrn a pokrytie. Ďalšie filtre: `search`, `kind`, `status`, `current_visibility`, `proposed_visibility`, `current_availability`, `proposed_availability`, `include_in_export`, `manual_override`; `sort` a `direction`. `matched_total` počíta priame zhody a `selectable_total` upraviteľné priame zhody, `matches_filter` odlišuje kontextový riadok. `filter_options.availability` zachová hodnoty zdroja pre vyhľadanie aj mimo centrálneho číselníka. `view=changes` zobrazí zmeny a ich rodičovský kontext, `view=issues` blokované a nespárované riadky s rodičmi. Filter sa použije pred stránkovaním, `total` označuje filtrovaný počet; súhrn a číselník dostupností zostávajú za celý náhľad. Predvolené `all` zachováva pôvodný kontrakt. Každý variant nesie meno/obrázok a aktuálnu viditeľnosť rodiča aj pri rozdelení stránkovaním.
- `POST /runs/{id}/edit`: `request_id`, `expected_revision`, `selection` (presné `codes` alebo `all_filtered` s filtrami a `excluded_codes`), `changes` (`visibility`, `availability`, `include_in_export`, `apply_to_every_export`). Zmeny a výsledok sa uložia transakčne do existujúceho dokumentu behu. `GET /runs/{id}/edits/{request_id}` obnoví konkrétny výsledok.
- `POST /runs/{id}/export`: `expected_revision` a `overrides` s `code`, voliteľnou `visibility` a `availability`. Opakovanie rovnakého zámeru vráti uložený výsledok; iný zámer nemení hotové CSV.
- `GET /runs/{id}/download`: nemenné CSV alebo 404 po jeho expirácii.

Migrácia `055_atomer_availability.sql` pridáva tri tabuľky. Modul `atomer_availability_migrate` patrí do explicitného runnera a SQL do API obrazu. Worker `services.atomer_availability_worker.run` sa pripája k existujúcemu lifecycle API. Migrácia sama nepridáva nastavenia, neaktivuje skladovú autoritu a nemení zásoby. Pri návrate kódu tabuľky a výsledky ponechajte; už ručne importované CSV sa návratom kódu nevracia.

Po siedmich dňoch, iba ak existuje novší úspešný export, sa starý celý zdrojový snapshot zhutní na exportované zmeny. Hashy, súhrn, audit, ručné rozhodnutia a dátumy zostávajú; posledný úspešný export zostáva plný. Historický detail uvádza toto zhutnenie.

Migrácia **064_atomer_feed_access.sql** pridáva evidenciu revízie a odtlačku pre tento čítací profil. Žiadny údaj o prístupe sa nevytvorí automaticky.

Najnovší globálny beh sa otvorí ako prvý. Dokončené CSV zobrazuje uložené hodnoty. Filter **Nepotvrdené Atomerom** porovnáva dotknuté polia jednoznačných identít s predchádzajúcim globálnym CSV rovnakého skladu. Pri staršom administratívnom zdroji používa čas tohto podkladu. Chýbajúci kód ani zmena návrhu nepotvrdzujú neúspešný import.

## xTrek workspace

Use xTrek → Availability to review the latest snapshot. Open an individual row with Edit, or select results across all filtered pages. Preparing and downloading a CSV creates a file. The independent observation in a later source shows whether the published field still differs. Stock adoption, order exports and billing have their own tabs. Only administrators configure incoming sources and credentials in Settings → Connections → Atomer. The old availability URL redirects with its query intact. The Atomer pull-access credentials are no longer offered in the UI.

## Priamy prenos z Hubu

V dostupnosti vytvorte čerstvý náhľad a skontrolujte zmeny. Pri priamom odoslaní si Hub uloží presnú verziu exportu. **Odoslať zmeny Northfinder do xTrek** zaradí potvrdené riadky pre pilot do frontu. V nastaveniach pripojenia možno zapnúť aj denný zápis z nasledujúcich denných behov. Predvoľba je vypnutá. Atomer pri tejto ceste nepotrebuje API prístup do Hubu.

Hub skontroluje skladovú kartu, aktuálnu zásobu a kód konkrétneho variantu v administrácii xTrek, potom upraví len zmenené pole dostupnosti alebo viditeľnosti a znova ho prečíta. Po prerušení overí uložený výsledok. Ak sa medzitým zmenila hodnota v obchode alebo v Hube, vytvorte nový náhľad. Fyzické počty riadi osobitný profil fakturačného skladu. Vypnutie denného zápisu zastaví čakajúce automatické riadky, už odosielaná zmena sa dooverí.

Po neistej odpovedi zvoľte **Overiť výsledok v Atomeri**. Ak spätné čítanie nepotvrdí zmenu, konkrétny pokus môžete uzavrieť bez zápisu a pripraviť aktuálny náhľad. Hub eviduje, kto tento krok urobil.
