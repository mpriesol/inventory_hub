# Ako overiť prepojenie karty s ponukou, faktúrou a e-shopom

**Stav k 29. 12. 2026.** Prvé štyri časti opisujú existujúce správanie a postup kontroly podľa kódu na revízii `2afd373d`. Posledná časť je návrh. Počty, intervaly a stav zdrojov vždy čítajte z príslušného prostredia.

## 1. Ktorá väzba chýba

Začnite jedným konkrétnym variantom a jeho skladovou jednotkou. V Hube ho identifikuje interné ID karty. Pri doplnení dodávateľa si karta zachováva svoje SKU.

| Otázka | Čo skontrolovať |
| --- | --- |
| Existuje karta? | Aktívny tovar, predajná jednotka, všetky platné čiarové kódy, staré SKU a aliasy. Overte aj vyradené identity a duplicity. |
| Pozná Hub objednávací kód? | Identifikátor `supplier_sku` spolu s konkrétnym dodávateľom. Môže pomôcť pri príjme aj bez dnešnej ponuky. |
| Je pripojená konkrétna ponuka? | Priama väzba v `product_supply_sources` a použiteľnosť zdroja. Samotný identifikátor či pôvod založenia karty ju nedokazuje. |
| Nájde kartu faktúra? | Otvorte detail dokladu a overte výsledné ID na konkrétnom riadku. Rozlišujte uložené priradenie, aktuálnu vypočítanú zhodu a samotnú ponuku. |
| Je priradená predajná položka? | Overte obchod, natívne ID produktu a pri variante aj ID variantu, kód a rodiča. xTrek na Atomeri, xTrek na Upgates, BIKETREK a pokladničnú položku posudzujte oddelene. |

Prehľad [Pripravenosť dodávateľov](supplier-catalog.md) a jeho detail medzier slúžia na hľadanie kandidátov. Záznam „bez väzby“ ešte môže mať existujúcu kartu. Pri neúplnom podklade zachovajte neznámy počet. Čísla za feed a B2B sa môžu prekrývať.

## 2. Kde sa rozhoduje o zhode

1. **Zdroj.** V katalógu skontrolujte posledný pokus aj čas posledného úspechu. Pri hlavnej produktovej vetve [plánovača](../api/inventory_hub/services/inventory_matching/plan.py) musí ísť o aktívnu ponuku z posledného dokončeného behu aktívneho produktového feedu. Staršie položky môžu zostať viditeľné po neúspešnom pokuse. Overte aj aktivitu dodávateľa v databáze a platnosť aktívnej súborovej konfigurácie. Samostatná dostupnosť má [osobitné podmienky](../api/inventory_hub/services/inventory_matching/availability.py).
2. **Identita.** [Spoločné vyhodnotenie](../api/inventory_hub/services/product_identity.py) pracuje aj s vlastníctvom kódov a očakávaným ID. [Plán automatického párovania](../api/inventory_hub/services/inventory_matching/plan.py) má ďalšie obmedzenia vrátane kontroly značky a variantu. Počet návrhov z detailu medzier preto môže prevýšiť počet automatických väzieb.
3. **Faktúra.** V [detaile faktúry](../frontend/src/components/InvoiceProductLines.tsx) má prednosť údaj B2B. [Zobrazený EAN](../api/inventory_hub/services/invoice_products.py) môže pochádzať aj z katalógu alebo karty. Pri kontrole pôvodu porovnajte `ean`, `b2b_ean`, `display_ean` a zdrojový riadok. [Kontrola archívneho dokladu](../api/inventory_hub/services/receiving_products.py) zámerne nepoužije umelo zostavené SKU z prefixu a vytlačeného kódu ako dôkaz identity. Samotné založenie karty preto nemusí vyriešiť riadok dokladu.
4. **Pravidelný beh.** [Úloha párovania](../api/inventory_hub/services/inventory_matching/job.py) sleduje zmeny uložených podkladov a vykonáva aj úplnú kontrolu. Nové externé údaje získavajú ich vlastné importy. Po zmene väzby znova overte dotknuté doklady a kanály, aj keď posledný beh nenavrhol žiadny ďalší zápis.

Správca môže skontrolovať výsledok posledného behu v **Pripravenosť → Párovanie kariet** a rozpis `stats` podľa dodávateľa cez `GET /api/suppliers/readiness/matching`.

| Výsledok | Ako ho čítať |
| --- | --- |
| `identity` | Overte použiteľný GTIN, značku, kód, druh a kvalitu položky. Počítadlo zahŕňa viac príčin než chýbajúci EAN. |
| `proof` | Skontrolujte dôkaz výrobného kódu konkrétnej jednotky, mapovanie zdroja a prefix značky. Patrí sem aj chýbajúci podklad na ďalšie posúdenie. Počítadlo neurčuje, ktoré pole chýba každému riadku. |
| `variant` | Nepodarilo sa preukázať bezpečnú zhodu so všetkými podmienkami danej vetvy. Skontrolujte parametre, vlastníkov a existujúce väzby. |
| `conflict`, `held` | Preskúmajte kolízie, blokácie importu, chránené alebo už obsadené väzby a pravidlá značky. Neobchádzajte ich druhou kartou. |
| `unavailable` | Pri zdroji iba z dostupnosti skontrolujte čerstvosť a dôkaz zásoby dodávateľa. Tento údaj neurčuje vlastný sklad. |
| Prázdny rozpis | Overte rozsah behu a stav zdroja. Môže ísť aj o dodávateľa bez oprávnených vstupov do plánovača. |

## 3. Postup pri náprave

- Uchovajte pôvodné reťazce a úvodné nuly. [Kontrola identifikátorov](../api/inventory_hub/services/identifiers.py) porovnáva overené GTIN-8/12/13 v 14-miestnom tvare. Neodstraňujte prípony ani nedopočítavajte číslice s cieľom vynútiť zhodu. Porovnajte všetkých vlastníkov a všetky parametre, ktoré odlišujú variant.
- Pri existujúcej karte a ponuke využite [náhľad väzby alebo Overiť zoznam SKU](supplier-card-links.md). Pri chýbajúcom kóde pre príjem Northfinderu použite postup **Dodávateľské kódy pre príjem** v tom istom návode. Doplnenie identifikátora, prevzatie EAN, pridanie ponuky a [pripojenie e-shopu](product-links.md) sú samostatné rozhodnutia.
- Pri rozdielnych EAN, veľkostiach, generáciách, značkách, počtoch v balení alebo viacerých vlastníkoch zastavte dotknutú identitu. Skontrolujte originál, údaje konkrétneho variantu, prípadne štítok. [Konsolidáciu duplicít](product-consolidation.md) posudzujte samostatne.
- Ak kartu nenájdete, pred založením skontrolujte aj pôvodné kódy e-shopov a možné kolízie s iným prefixom. Dodržte [pravidlá SKU](sku-policy.md). Dodávateľský kód sa stáva dôkazom výrobného kódu iba podľa overeného pravidla pre daný zdroj a variant.
- Po oprávnenom zápise načítajte kartu, príslušnú ponuku, faktúru a konkrétnu položku obchodu znova. Porovnajte ID, skontrolujte zvyšné rozpory a obnovte Pripravenosť. Pri neistej odpovedi najskôr overte uložený výsledok. Identitu overujte oddelene od príjmu, cien, zásob a publikovania.

## 4. Krabica a kus

Pri rovnakých voľných kusoch použite jednu kartu v kusoch a v **Dodávatelia → detail dodávateľa → Balenia** overte GTIN alebo kód krabice, EAN kusu a počet kusov. [Dodávateľské balenia](../api/inventory_hub/services/supplier_packs.py) podporujú aj GTIN-14 krabice. Krabicový kód nepatrí medzi čiarové kódy kusu.

Pri krabici po 10 kusoch môžu byť na faktúre dve krabice po 50 EUR alebo 20 kusov po 5 EUR. Pri prvom riadku je faktor 10, pri druhom 1. Obe možnosti znamenajú pri úplnom fyzickom prevzatí 20 kusov za 100 EUR bez DPH. Potvrďte jednotku konkrétneho riadka. Pôvodný doklad ostáva nezmenený. Pozrite [jednotky, skeny a príjem](stock-units.md) a [zmiešaný príjem](mixed-receiving.md).

Pri predaji viacerých počtov rovnakých voľných kusov použite samostatne overený [predajný násobok](shared-stock-sales.md). Nerozoberateľný set, pár alebo zapečatený výrobok s odlišným obsahom posudzujte ako vlastnú predajnú jednotku. Založením väzby nevznikajú fyzické kusy.

## 5. Návrh rozšírenia na posúdenie

Nasledujúce pravidlá **nie sú implementované týmto dokumentom**.

1. Pre každý vstup uchovať pôvod, verziu, jednotku, EAN pred obohatením a dôvody výsledku. Oddeliť chybu importu od chýbajúceho údaja v zdroji. Oddelene počítať identifikátory, priame ponuky, riadky dokladov a predajné varianty.
2. Po zmene karty, ponuky, faktúry, balenia alebo kanála znovu posúdiť súvisiace otvorené riadky podľa starých aj nových kľúčov. Zachovať úplnú kontrolu. Rovnaký vstup v inom poradí musí skončiť rovnakým výsledkom.
3. Automaticky prijať iba jednu preukázanú identitu bez rozporov. Pri chýbajúcom GTIN vyžadovať už overený kľúč v správnom rozsahu alebo osobitne validované pravidlo pre zdroj a presný variant. Podobnosť textu zoraďuje návrhy pre človeka. Pri neznámej jednotke nepovoľovať automatický prepočet.
4. Pred zapnutím pravidla porovnať náhľad so známymi prípadmi mimo jeho prípravy. Zahrnúť chybnú veľkosť, zamenenú príchuť, rovnaký EAN na dvoch kartách, krabicu účtovanú po kusoch, starý feed po chybe, súbežné založenie aj opakovanie. Zmenu vlastníka po účtovaní odovzdať na kontrolu bez prepisu histórie.
