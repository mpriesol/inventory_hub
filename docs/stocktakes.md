# Inventúra skladu

V hlavnom menu otvorte **Inventúra**. Na začiatku sú rozpracované počítania aj formulár novej inventúry. Priamy odkaz s identifikátorom otvorí konkrétne počítanie. Zvoľte **Iba preveriť stav** pre report, pri ktorom Hub blokuje skladový zápis aj na serveri. **Počítať s možnosťou opravy** umožní po počítaní podľa potreby schváliť rozdiely iba vo zvolenom rozsahu. Starší report otvoríte z histórie. Každé počítanie patrí jednému skladu.

## Rozsah

- **Vybrané položky** načíta karty do náhľadu. Vyhľadajte a zaškrtnite ľubovoľné varianty. Výber zostáva zachovaný medzi stránkami a vyhľadávaniami.
- **Vybraná kategória** zobrazí karty kategórie. Začatie zahrnie celú zvolenú kategóriu vrátane kariet na ďalších stranách náhľadu.
- **Celý sklad** zachytí všetky fyzické karty so začatou evidenciou v zvolenom sklade. Pri počítaní možno pridať aj neočakávaný nález. Riadky s potvrdenou nulou sa zobrazia pri vyhľadaní alebo po započítaní.

Náhľad je určený na čítanie. Tlačidlom **Začať** sa uloží rozsah a východiskové fyzické množstvá vrátane rezervovanej a karanténnej zásoby. Pri cielenej kontrole sa ihneď zobrazia aj vybrané karty s nulou alebo s nepotvrdeným stavom (**?**). Známu kartu mimo výberu Hub odmietne. Neznámy EAN umožní zdokumentovať ako samostatný nález bez karty. Report porovnáva výlučne zaradené položky.

## Sekcie inventúry (H1)

Názvy slúžia len danému počítaniu. Sekcia nevytvára trvalé skladové miesto, rezerváciu ani pohyb zásoby. Kým sekcie nepoužívate, môžete počítať ako doteraz. Po založení prvej sekcie si každý človek na svojom zariadení vyberie otvorenú sekciu. Pracujte pod samostatnými účtami. **Uzavrieť sekciu** zastaví skenovanie aj úpravy jej počtov pre všetkých. Každý začatý nález treba najskôr opísať.

**Presunúť** umožní zmeniť miesto už spočítaného tovaru aj po uzavretí niektorej sekcie. Zadajte zdroj, cieľ a množstvo. Pôvodný sken zostane v denníku. Tam uvidíte aj obe miesta, množstvo, čas a autora presunu. Skoršie kusy bez umiestnenia možno presunúť zo zdroja **Bez sekcie**. Celkový počet sa nemení. Pri súbežnej zmene rovnakého riadka ho najprv obnovte a skontrolujte.

**Upraviť** mení počet iba vo vybranej sekcii. Nula v jednej sekcii nepotvrdí nulu v celom sklade. Ak opravíte posledný započítaný kus na nulu, karta zostane na preverenie. Na potvrdenie neprítomnosti v celom sklade použite osobitné počítanie bez sekcií podľa H6.

## Vyhľadanie a sken

Pole **Vyhľadať položku** filtruje podľa slov v názve, SKU, ďalších evidovaných kódov a EAN vrátane alternatívnych EAN. Čítačka s klávesom Enter v ňom iba vyhľadáva. Pri zameraní tohto poľa sa zastaví aktívna kamera. V poli **EAN na započítanie** potvrďte kód klávesom Enter alebo tlačidlom **Pridať sken**. Každý nový sken cez toto pole alebo kameru pridá jednu skladovú jednotku. Viaceré jednoznačne spárované EAN tej istej karty sa sčítajú.

Panel poslednej napípanej položky aj riadok v zozname zobrazujú spočítané a očakávané množstvo a stav. Zelená označuje zhodu, oranžová rozdiel alebo nález na posúdenie. **Upraviť** nastavuje konečné množstvo. Kliknutie na názov otvorí spoločnú skladovú kartu s detailom pre správny sklad. Po jej zatvorení zostáva rozpracované počítanie, filter a miesto v zozname. Pri položke bez karty sa otvorí detail zaznamenaného nálezu.

Pri každom neznámom EAN Hub započíta jeden kus a hneď otvorí formulár. Povinná je poznámka, voliteľné sú názov, výrobca, veľkosť a farba. **Uložiť nález a pokračovať** odblokuje ďalší sken obsluhy. Nevybavený nález prežije obnovenie stránky a opakovanie požiadavky zachová pôvodný počet. Ďalší operátor môže počítať súčasne alebo dokončiť opustený nález. Počítanie možno ukončiť po uložení všetkých poznámok. Každý sken a uložený popis zostávajú v denníku. Záznam nevytvorí novú skladovú kartu.

## Nálezy a skúška bez zápisu (H1 a H2)

Pri výrobku bez štítka kliknite na **Nález bez čitateľného kódu**. Ak Hub pri skene nájde viac kandidátov, ponechá nález bez karty. Ak viete o spoločnom kóde na rôznych veľkostiach, označte pred skenom **Ďalší kód patrí viacerým variantom** aj pri jedinej známej karte. Vo formulári skontrolujte celkové množstvo vrátane prvého kusu a jednotku. Doplňte známe údaje vrátane kategórie a kódu výrobcu. Pri metroch možno zadať desatinné množstvo.

Zapíšte číslo nálezu na lístok k tovaru, aby sa dal fyzicky dohľadať. Ide o poradové číslo udalosti v inventúre, preto čísla nemusia nasledovať po sebe. Samostatné nálezy sa v novom rozhraní nezlúčia ani pri rovnakom kóde. Dohľadajte ich podľa čísla, v denníku a v CSV výsledkov. Opis nenahrádza neskoršie prepojenie s kartou.

1. Zvoľte **Iba preveriť stav** a **Vybrané položky**, zaškrtnite variant s jednoznačným EAN a začnite. Vytvorte Predajňu a započítajte tri kusy. Vytvorte Sklad, započítajte dva kusy rovnakého variantu a Sklad uzavrite. Presuňte jeden kus z Predajne do Skladu. Overte 2 + 3 = 5 kusov.
2. Vyberte Predajňu. Vložte skúšobných 13 núl `0000000000000` do poľa na započítanie. Tento vstup sa nepoužije ako skutočný EAN. Zapíšte čierne tričko M s celkovým počtom 2. Ďalšie tričko L bez štítka zapíšte bez kódu, 1 kus. Pri poslednom kuse XL označte viac variantov a zopakujte pôvodný známy EAN.
3. Po obnovení majú tri nálezy rôzne čísla, vlastné poznámky a množstvá 2, 1 a 1. Pôvodný variant má stále 5 kusov. V sekciách tak bude 6 a 3 kusy vrátane nálezov. Ukončite počítanie, skontrolujte výsledok a uložte ho bez zmeny skladu.

## Dávky nálezov

Počas počítania rozbaľte **Nálezy na dohľadanie**. Počítadlo sa zvýši po uložení opisu očíslovaného nálezu bez karty s kladným množstvom. Päť rovnakých tričiek v jednom náleze zaberie jedno miesto v dávke. Staršie záznamy bez čísla a podklady o chýbajúcom tovare skontrolujte samostatne.

1. Pri desiatich prípadoch zvoľte **Stiahnuť ďalších 10 nálezov**. Menšiu skupinu môžete poslať kedykoľvek cez **Stiahnuť zvyšok**. Pri spoločnom počítaní najprv stlačte **Obnoviť**. Hub vyberie ďalšie pripravené nálezy zo spoločného zoznamu.
2. Priložte stiahnutý súbor JSON k správe pre Codeyho v chate. Stav **Stiahnuté** znamená, že Hub vytvoril dávku. Súbor odošlete vy. Obsahuje aj poznámky, preto do nich nepíšte osobné údaje. Medzitým môžete ďalej počítať.
3. V tej istej inventúre zvoľte **Načítať výsledok (JSON)** a vyberte vrátený súbor. V **Náhľade výsledku** rozbaľte návrhy, kliknite na SKU a porovnajte veľkosť, farbu, jednotku a množstvo s označeným tovarom. Ak niektoré priradenie nesedí, zvoľte **Zrušiť** a vyžiadajte opravu súboru.
4. Tlačidlom **Potvrdiť výsledok dávky** priradíte spočítané kusy v inventúre. Pôvodné rozdelenie vrátane uzavretých sekcií zostane zachované. Tovar znova neskenujte. V časti **Nálezy a ich stav** uvidíte výsledok aj po obnovení.

| Stav | Čo urobiť |
| --- | --- |
| Vyriešené | Cez SKU otvorte kartu. Pôvodný nález zostal v histórii, do súčtu sa započíta len na karte. |
| Na preverenie | Prečítajte otázku. V zozname položiek vyhľadajte pôvodné číslo nálezu, zvoľte **Upraviť**, doplňte poznámku a uložte. Pri počítaní po sekciách potrebujete otvorenú sekciu. Pri doplnení opisu zachovajte jej miestny počet. |
| Zmenené po odoslaní | Starší výsledok tento nález preskočí. Overte aktuálny opis, umiestnenie a počet. Novú verziu s kladným množstvom stiahnite v ďalšej dávke. |

**Pred ukončením počítania** pošlite aj zvyšok a skontrolujte otvorené otázky aj dávky bez výsledku. Po ukončení ostáva prístup k histórii a pôvodným súborom. Ak ešte potrebujete zapracovať výsledok, pred definitívnym uložením reportu alebo prijatím zvoľte **Pokračovať v počítaní**.

### Ako vrátiť súbor a riešiť chyby

- V pôvodnom JSON sa dopĺňa iba `results`. Pre každú dvojicu `find_no` a `version` vyplňte práve raz buď presné aktuálne `sku`, alebo otázku `question`. Druhá hodnota ostáva `null`. Identifikátory inventúry a dávky, číslo dávky a celé `items` vrátane množstiev musia zostať pôvodné.
- Výsledok môže odkazovať na aktívnu skladovú kartu s rovnakou jednotkou. Ak už EAN patrí známym kartám, vybraná karta musí byť medzi nimi. Pri kontrole vybraných položiek alebo kategórie musí byť karta v pôvodnom rozsahu. Pri celoskladovej inventúre možno priradiť aj dodatočne založenú kartu. Vytvorenie karty riešte samostatne. Import nemení kartu, EAN, fyzický sklad ani e-shopy.
- Pri strate odpovede použite **Znova načítať tú istú dávku**. Pôvodný súbor nájdete aj pri čísle dávky cez **Stiahnuť znova**. Ak neviete, či sa potvrdenie uložilo, načítajte rovnaký výsledok. Opakovanie nepripočíta kusy druhýkrát. Už potvrdený výsledok sa nedá prepísať iným súborom.
- Ak sa údaje zmenili po zobrazení náhľadu, Hub zastaví potvrdenie. Súbor načítajte znova a skontrolujte nový náhľad. Ak sa uložil výsledok, ale chýbajú nové počty, stlačte **Obnoviť** v hornej časti inventúry.

## Skúška H3

1. V **Inventúre** zvoľte **Iba preveriť stav** a **Vybrané položky**. Zaškrtnite jednu aktívnu skladovú kartu s jednotkou **ks**. Stlačte **Vyskúšať 12 nálezov** a potvrďte. V histórii vznikne samostatná **Skúška nálezov**. Hub pripraví všetky záznamy, nič nemusíte skenovať.
2. V časti **Nálezy na dohľadanie** zvoľte **Stiahnuť ďalších 10 nálezov** a potom **Stiahnuť zvyšok (2)**. V riadku **Dávka 1** kliknite na **Stiahnuť skúšobný výsledok**. Tento súbor vyberte cez **Načítať výsledok (JSON)**. Na skúšku nepotrebujete chat.
3. Overte, že prvý nález má 5 ks a SKU vybranej karty. Pri ďalších deviatich čakajte otázku. Zvoľte **Potvrdiť výsledok dávky**. Rozbaľte jeden nález **Vyriešené** a jeden **Na preverenie**. Druhá dávka s dvoma nálezmi zostane v stave **Stiahnuté**.
4. Načítajte ten istý skúšobný výsledok ešte raz. Hub oznámi, že je už uložený. Pri vybranej karte má byť stále 5 ks. V uzavretej sekcii **Skúška - Predajňa** má zostať 10 ks a v **Skúška - Sklad** 6 ks, spolu 16 ks. Zvoľte **Ukončiť počítanie** a **Uložiť výsledky bez zmeny skladu**.

## Súhrn a rozpis

Pripnutá horná lišta, filtrované výsledky a rozpis podľa značky či kategórie používajú napríklad **1 prod / 3 kar / 8 ks**. Každá metrika ráta rôzne lokálne materské produkty, príslušné skladové karty a množstvo. Samostatná karta predstavuje jeden model a jednu kartu. Viaceré predajné kanály tej istej karty počet nezvyšujú. Pokladňové zoskupenie v e-shope neurčuje lokálnu rodinu. Neidentifikovaný nález má iba množstvo. Metre, páry a balenia majú vlastné jednotky. Na menšej obrazovke možno lištu posúvať vodorovne.

V **Rozpise podľa značky alebo kategórie** je celkový počet identifikovaných kariet vo výbere a pod ním samostatné materské produkty a varianty patriace do lokálnych rodín. Kliknutím na názov značky alebo kategórie rozbalíte jej vlastné počty. Model so štyrmi variantmi tvorí jeden model a štyri karty. V rozpise kariet je v tomto prípade nula samostatných položiek a štyri varianty. V záverečnom reporte otvorí **Rozpis položiek** počty pre celý zvolený filter, vrátane strán mimo aktuálnej obrazovky. Nálezy bez karty do týchto súčtov nevstupujú.

**Obnoviť** znovu načíta uložený stav tej istej inventúry vrátane skenov kolegov. Zachová filtre a pôvodný referenčný stav. **Ukončiť počítanie** zastaví skenovanie a otvorí report. Hub označí karty s pohybom od začiatku. Kontrolnú inventúru možno uložiť ako report alebo sa vrátiť k počítaniu. V režime s možnosťou opravy je dostupná aj tretia voľba.

- **Uložiť výsledky bez zmeny skladu** definitívne uzavrie inventúru ako report. Výsledky, denník, tlač a export sú dostupné z histórie.
- **Pokračovať v počítaní** znovu otvorí tú istú inventúru. Zachová pôvodný referenčný stav a všetky zaznamenané počty. Predchádzajúce návrhy a schválenia tým stratia platnosť.
- **Ukončiť a prijať rozdiely** otvorí náhľad skladových opráv. Zápis nastane až po druhom schválení.

## Uloženie a súbeh

Migrácia 073 ukladá hlavičky, riadky a udalosti. Migrácia 074 dopĺňa rozsah, kľúč produktovej rodiny a vyhľadávacie kódy. Staršie inventúry zostávajú celoskladové. Pre ich známe riadky sa rodina a kódy doplnia z kariet dostupných pri migrácii. Pôvodné množstvá a udalosti ostávajú zachované. Nové inventúry zachytia identitu a rozsah pri začatí.

Identifikátor požiadavky umožňuje zopakovať začatie s rovnakým výberom, sken, úpravu aj uzavretie. Paralelné skeny sa sčítajú. Absolútna úprava kontroluje verziu riadka a uzavretie kontroluje verziu celej inventúry. Pri staršom stave sa zobrazí aktuálny výsledok.

## Rodiny a záverečný report

V zobrazení **Varianty podľa rodiča** sú karty tej istej rodiny za sebou. **Materské produkty** zobrazuje jeden rozbaliteľný riadok rodiny s počtom skladových variantov a množstvami v inventúre. Pri vyhľadaní jediného variantu zostáva viditeľný výsledok celej rodiny v rozsahu inventúry. Filter **Stav rodiča** hodnotí každú kartu. Chýbajúci kus vo veľkosti M a nadbytočný kus v XL sú rozdiel aj pri rovnakom súčte. Neoverená zásoba má vlastný stav.

Po ukončení možno vybrať zhody, chýbajúce množstvá, prebytky s kartou, nálezy bez karty a neoverené položky. **Exportovať CSV** aj **Vytlačiť zoznam** zahrnú všetky strany vybraného výsledku s názvom, rodičom, SKU, EAN, očakávaným a napočítaným množstvom a jednotkou. Neznámy nájdený EAN je nález. Ak podľa podkladu niečo chýba a skladová karta neexistuje, počas počítania použite **Zaznamenať chýbajúci tovar bez karty**. Zadajte názov, zdroj očakávania a kusy. Voliteľný EAN spojí nález s týmto podkladom. Taký záznam nevytvorí kartu ani fyzický pohyb.

**Denník počítania** zobrazuje poradové číslo, čas, obsluhu, SKU alebo skenovaný EAN, pôvodný a nový počet. Najnovší záznam je hore. Staršie záznamy sa dajú postupne načítať. Otvorený denník obnovuje najnovšiu stranu aj pri skenovaní kolegom. Opakovanie už prijatej požiadavky zachová jediný záznam.

## Overené nuly (H6)

V **Vybraných položkách** zvoľte sklad a filter **Skladová evidencia**. Prehľad uvádza počty za sklad aj pri prepnutí filtra, pokiaľ je zobrazená prvá stránka bez vyhľadávania. Karty s otáznikom nemajú potvrdené množstvo. Pozor, zaškrtnuté karty zostanú vybrané aj po zmene filtra. V skúške stačí tento náhľad.

Pri skutočnom prechode v I7 spracujte najprv výsledok fyzickej inventúry. Porovnajte všetky sekcie vrátane rezervovaného a poškodeného tovaru. Skontrolujte aj karty vzniknuté počas počítania a všetky nálezy. Ak zostal nález bez karty s kladným množstvom, Hub zastaví hromadné nulovanie nenapípaných položiek. Skontrolujte prípadné [predaje a výdaje](stocktake-h4.md).

Pre overené staršie karty s otáznikom založte **samostatnú** inventúru s možnosťou opravy, bez sekcií. Vyberte iba konkrétne položky, pri ktorých ste preverili všetky miesta. Cez **Upraviť** výslovne zadajte 0. Ak sa kus našiel, zadajte skutočné množstvo. Neoverené nechajte bez počtu. Náhľad skontrolujte osobitne, bez hromadného nulovania. Vyžaduje dve schválenia a má vlastnú zálohu aj obnovu. Pri zásahu počas inventúry kartu prepočítajte znova. Predchádzajúci historický pohyb sa eviduje pre porovnanie, jeho množstvo sa nepreberá.

V izolovanej skúške ostali existujúce 2 kusy zachované. Preverená karta prešla z otázniku na nulu a po obnove späť na otáznik. Nedotknutá karta zostala neoverená. Samostatné [pravidlo pre skutočne nové karty](stocktake-h6-new.md) je až do schválenia prechodu vypnuté.

## Prijatie do skladu

1. Ukončite počítanie a skontrolujte záverečný report. V kroku **Pripraviť náhľad zmien** rozhodnite, či výslovne potvrdzujete nulu aj pri nenapípaných položkách s kladnou evidenciou. Bez tohto výberu zostanú na riešenie. Karta bez potvrdenej zásoby môže dostať nulu iba na základe výslovného fyzického počtu.
2. Náhľad uvádza každý zápis, východiskové a cieľové množstvo, rozdiel, jednotku, začiatok evidencie a výnimky. Zmena skladu po začatí, chýbajúca identita, prekročené rezervácie a karanténa alebo nevyriešený prechod na FIFO sa uvedú medzi výnimkami. Pri prírastku bez doloženej ceny ostane nákupná cena neznáma.
3. Prvý prihlásený používateľ skontroluje údaje, zaškrtne potvrdenie a zvolí **Schváliť zobrazené rozdiely**. Náhľad platí 30 minút. Druhý používateľ pod vlastným účtom otvorí rovnaký výsledok, skontroluje zmeny a potvrdí **Ukončiť a prijať rozdiely** aj upozornenie o prepísaní skladových množstiev. Príprava náhľadu sama nie je schválením.
4. Hub v jednej transakcii zachytí zálohu, zaúčtuje rozdiely ako nemenné pohyby cez FIFO a uloží výsledok. Súbežná zmena dotknutého stavu zastaví celý zápis. Opakovanie už vykonaného potvrdenia vráti pôvodný výsledok. Obaja schvaľovatelia sú uvedení pri reporte.

## Záloha a obnova

Pri každom novom prijatí je v histórii inventúry dostupná **Záloha pred prijatím**. Pre každú položku obsahuje množstvo pri začatí inventúry, evidované množstvo tesne pred zápisom a napočítaný výsledok. Zoznam možno stiahnuť ako CSV. Pri neoverenej zásobe zostáva hodnota neznáma. Ku každej menenej karte sa navyše uchováva stav evidencie, ocenenia, vrstiev FIFO a odkaz na pôvodný opravný pohyb.

**Obnoviť stav pred prijatím inventúry** zobrazí dotknuté karty, množstvá po prijatí a cieľ obnovy. Prvý osobný účet schváli tento návrh. Druhý účet ho do 30 minút skontroluje a potvrdí. Hub skontroluje pohyby, zásobu, rezervácie a stav vrstiev pred celým zápisom aj pod zámkom každej karty. Pri následnom predaji, príjme alebo zmene ocenenia dotknutej karty zobrazí konflikt a ponechá všetky položky bez zmeny. Pohyb na inej karte obnovu neblokuje.

Obnova zapisuje kompenzačné pohyby. Pri pôvodnom úbytku vráti do pôvodných vrstiev rovnaké množstvá s pôvodnými cenami a poradím FIFO. Pri pôvodnom prebytku odoberie vrstvu vytvorenú danou inventúrou. Karta, ktorej evidencia sa začala až prijatím, sa vráti do predchádzajúceho neovereného stavu, vrátane starého neovereného zostatku, ak existoval. Pôvodný report, záloha, prijatie aj obnova zostávajú dohľadateľné. Záloha sa vzťahuje na sklad v Hube a položky tejto inventúry. Pri starších prijatiach pred zavedením záloh sú v reporte dostupné pôvodné evidované množstvá; rozhranie jasne označí chýbajúcu úplnú zálohu.

Migrácia 075 dopĺňa názov rodiny, doklad očakávania, poradie a množstvá udalostí a náhľady prijatia. Migrácia 076 dopĺňa povinné poznámky, uzavretie bez zápisu, schválenia, zálohy a záznamy obnovy. Migrácia 081 dopĺňa sekcie a rozdelenie kusov, 082 číslo nálezu, jeho typ a kód výrobcu. Staršie záznamy zostávajú použiteľné bez dopĺňania vymyslených údajov. Nasadenie samo nezapisuje do zásob. [Skladové opravy a FIFO](stock-adjustments.md).

Inventúra používa tmavé plochy a typografiu Hubu. Zhoda zostáva zelená, rozdiely a neznámy nález oranžové. Textový stav zostáva pri každom výsledku a report má samostatný tlačový štýl.

## Nasadenie H3

[Migrácia 083](../infra/db-init/083_stocktake_batches.sql) rozširuje existujúce tabuľky o `practice` a `resolved_key` a pridáva nemenné dávky a výsledky. Spúšťa ju [modul migrácií inventúry](../api/inventory_hub/stocktake_evidence_migrate.py) po 082. Pôvodným nálezom spätne nepriraďuje karty.

**Po prvom priradení nasadzujte iba opravy, ktoré rozumejú `resolved_key`.** [Priradenie](../api/inventory_hub/services/stocktake_link.py) uchová pôvodný riadok aj jeho množstvá v sekciách ako doklad a pridá ich k cieľovej karte. Staršia aplikácia by započítala oba riadky. Zachovajte schému aj históriu a nasaďte kompatibilnú opravu API a rozhrania podľa [postupu aktualizácie](../api/POSTGRES_SETUP.md).
