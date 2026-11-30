# Predajné faktúry xTrek vystavené v Hube

Správca otvorí **xTrek → Fakturácia**. Hub použije pripojenie objednávok z časti **Nastavenia → Pripojenia → Atomer**. Nastavenie vystavovateľa, dátumu prechodu a číselného radu je samostatné od skladovej synchronizácie.

## Náhľad a vystavenie

1. Ulož overené údaje vystavovateľa a vyhradený číselný rad. Dátum prechodu určuje najstarší dátum vytvorenia objednávky, ktorú môže Hub prevziať. Poradové číslo začína zadanou hodnotou v roku prechodu a od 1 v novom roku. Číslo má tvar **PREDPONA-ROK-PORADIE**.
2. Zadaj číslo objednávky, dátum skutočného dodania a splatnosť. Hub otvorí aktuálny detail xTrek, overí číslo objednávky a použije fakturačnú adresu, položky, sadzby DPH, dopravu, poplatok a zľavu. Súčet spočíta z presných desatinných hodnôt a porovná s originálom v Atomeri. Chýbajúci alebo rozporný údaj zobrazí na kontrolu. [Detail objednávky v Atomeri](https://help.atomer.com/e-shop/objednavky/detail-objednavky/).
3. Po overení vypnutia pôvodného vystavovania pre tento rozsah môže správca zapnúť vystavovanie v Hube. Pri vystavení obsluha potvrdí dodanie odberateľovi a skontroluje prípadné preddavky a už vystavené doklady. Hub opätovne načíta aktuálne údaje pred pridelením čísla. Zmena objednávky vyžaduje nový náhľad.
4. Vystavený doklad a PDF sa otvoria v spoločnom archíve Faktúr. Pre účtovníctvo vyber **Predajné**, xTrek a obdobie. Vybrané doklady možno stiahnuť ako ZIP s presnými originálmi a kontrolnými súčtami. [Export pre účtovníctvo](invoice-archive.md).

Hub vystavuje tuzemské spotrebiteľské a firemné faktúry v EUR pri dodaní. Ak už Atomer eviduje faktúru k objednávke, obsluha dostane výzvu na jej kontrolu. Z detailu faktúry môže vystaviť plný alebo čiastočný dobropis až do zostávajúcej hodnoty účtovaných riadkov. Každý má vlastné číslo a odkaz na originál. Úhrada, refundácia a fyzické vrátenie tovaru majú samostatné postupy.

Preddavky a zahraničné objednávky sú mimo rozsahu úvodného prechodu. Pre tuzemské plnenia, na ktoré sa od 1. januára 2027 vzťahuje povinná elektronická fakturácia, treba vybrať certifikovaného digitálneho poštára a overiť celý prenos aj opravy. Pred odstavením Extranetu je potrebné vyexportovať a overiť historické originály. Extranet ponúka tlač označených faktúr a účtovné exporty. [Finančná správa SR – eFaktúra](https://www.financnasprava.sk/sk/podnikatelia/dane/dan-z-pridanej-hodnoty/e-faktura) · [Fakturačný systém Atomeru](https://help.atomer.com/e-shop/objednavky/fakturacny-system/).

V archíve sa uchovávajú nemenné PDF, údaje na vystavenom doklade a audit vystavenia. Archivácia v rozhraní je vratná a zachová PDF. Obnova vyžaduje spolu databázu a úložisko originálov. Doklady platiteľa DPH uchovávaj desať nasledujúcich rokov po roku, ktorého sa týkajú. [Zákon o DPH, § 71 až § 76](https://www.slov-lex.sk/ezbierky/pravne-predpisy/SK/ZZ/2004/222/20260101).

## API a kontroly

Správcovská cesta je **/api/atomer-billing**. Odpovede majú zakázané ukladanie do cache. Konfigurácia a prepínač vyžadujú aktuálnu revíziu. **POST /preview** vráti podklady a ich odtlačok. **POST /issue** vyžaduje presne ten istý zámer a jedinečné UUID. Po strate odpovede sa stav obnoví cez **GET /operations/{request_id}**. Vystavenie používa v jednej transakcii číselný rad, spoločný archív a jedinečnosť objednávky. Opakovanie vráti už vystavený doklad. Operácia **POST /invoices/{invoice_id}/credit** má vlastné UUID.

Migrácia 069 vytvorí prázdne tabuľky nastavení, číselných radov a vydaných dokladov. Vystavovanie je po nasadení vypnuté. Testy používajú syntetickú objednávku, izolovaný PostgreSQL a Chromium. Overujú súčet objednávky, DPH a zľavu, opakovanie pri súbehu, zmenu náhľadu, ochranu vystaveného dokladu a sklad po vystavení dobropisu.

Operators find sales billing under xTrek → Billing. Order review links carry the order number. Issuer configuration lives under Settings → Connections → Atomer.

## Tuzemské firmy a čiastočné opravy

Pred vystavením možno opraviť odberateľa, adresu a identifikátory, množstvo, názov, sadzbu a jednotkovú cenu riadka. Nový náhľad počíta sumy v desatinných číslach a pri vystavení znovu preverí zdroj aj úpravy. V archíve zostáva dôvod a odtlačok zdrojových údajov. Pri príznaku firmy treba potvrdiť firemnú identitu. Pre tuzemské firemné plnenia v podporovanom režime od 1. januára 2027 vyžaduje Hub pripojenie digitálneho poštára. Rozhoduje dátum dodania. Dobropis k pôvodnej PDF faktúre Hubu za dodanie do konca roka 2026 možno vyhotoviť aj pri neskoršej vratke. Pre nové plnenie podliehajúce eFaktúre sa vystavenie zastaví pred pridelením čísla. [Prechodné ustanovenia zákona o DPH](https://static.slov-lex.sk/static/SK/ZZ/2025/385/20270101.print.html).

Na detaile vydanej faktúry otvorte **Vystaviť dobropis**. Vyberte zostávajúcu sumu alebo konkrétne položky a množstvá. Zľava na objednávke sa rozdelí podľa vrátenej hodnoty tovaru v príslušnej sadzbe DPH. Pri viacerých vratkách sa centové rozdiely vyrovnajú oproti celku pôvodného riadka. Vydanie dobropisu nezakladá fyzickú vratku. Pôvodný doklad a PDF zostávajú v archíve. Každý dobropis má vlastné číslo a väzbu na originál.

Pred produkčným prechodom overte vystavovateľa, číselný rad a skúšobné PDF s účtovníčkou. Podmienky eFaktúry uvádza [Finančná správa SR](https://www.financnasprava.sk/sk/podnikatelia/dane/dan-z-pridanej-hodnoty).

**Vystaviť a pripojiť k objednávke** uloží PDF a v rovnakej databázovej transakcii pripraví odkaz. Hub doplní číslo a interný odkaz do poznámky konkrétnej objednávky. Používa funkciu Atomeru na doplnenie textu s vypnutou voľbou prepísania. Zápis overí na detaile. Elektronické doručenie zákazníkovi a natívny archív Extranetu sú samostatné funkcie. Po prerušení overte stav na detaile faktúry.

Rovnaký odkaz možno pripojiť z detailu už vydanej faktúry. Pri staršej objednávke Hub použije presné vyhľadávanie podľa ID. Po negatívnom spätnom overení môže správca zopakovať pripojenie. Pred zápisom sa vždy overí aktuálna poznámka.

## Oprava vystavenej faktúry

Na detaile vyberte **Opraviť vystavenú faktúru**. Ak má faktúra zostatok, Hub otvorí vytvorenie dobropisu. Po úplnom dobropisovaní vyberte **Pripraviť opravenú faktúru**. Objednávka sa predvyplní, dôvod opravy sa zobrazí aj na novom PDF. Pred vystavením môžete upraviť dátumy, odberateľa a položky. Po predchádzajúcej skutočnej vratke skontrolujte množstvá, ktoré majú zostať na novom doklade.

Nové číslo dostane iba jedna náhrada konkrétneho originálu. Pôvodná faktúra, dobropisy aj náhrada majú vlastné PDF. V objednávkach odkaz na fakturáciu nájde aktuálnu faktúru. Vystavenie ani oprava nemenia úhrady alebo skladové pohyby.
