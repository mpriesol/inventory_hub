# Úhrady a finančný prehľad faktúr

Hub eviduje doklady vystavené dodávateľom alebo e-shopom. Platby v tejto evidencii sú ručne zaznamenané účtovné skutočnosti; neposielajú peniaze, nevystavujú faktúru a nemenia príjem ani sklad. Pôvodný súbor, ceny a položky zdrojového dokladu zostávajú v archíve.

## Sumy a stav

Finančný prehľad používa sumu vrátane DPH a skutočný zostávajúci zostatok. Čiastočná úhrada 30 EUR na faktúre 100 EUR znamená 70 EUR zostávajúcich na úhradu. Splatnosť sa posudzuje iba pri známom nenulovom zostatku. Neznáma cena, mena alebo doterajšia úhrada zostáva neznáma; nenahrádza sa nulou, EUR ani predvolenou sadzbou DPH.

Sumy sa počítajú cez `Decimal`. Nové finančné API vracia desatinné reťazce a odlišuje `"0.00"` od `null`. Pri ručnej oprave celkovej sumy, sadzby alebo základu DPH na samostatne nahratom doklade sa odvodený základ, daň a suma s DPH prepočítajú spolu s presnosťou na cent. Prijaté doklady zo synchronizácie dodávateľa alebo e-shopu nemenia obchodné údaje ručnou úpravou; upraviť možno poznámku a splatnosť. Po prvom ručnom zázname platby je finančný základ uzamknutý aj na samostatne nahratom doklade.

Dobropis má vo finančnom prehľade záporný účinok bez ohľadu na to, či ho vystaviteľ zapísal kladnými alebo zápornými sumami. Pôvodné hodnoty zostávajú zachované. Vyrovnanie dobropisu zapisuje zápornú uhradenú sumu; vrátenie tohto vyrovnania má opačné znamienko. Zostatok je vedený samostatne pre každý doklad. Hub automaticky nezapočítava dobropis proti inej faktúre.

Pri nákupnom dobropise detail zobrazí čísla pôvodných faktúr uvedené na doklade. Odkaz sa sprístupní, keď sa v databáze nájde práve jedna nákupná faktúra toho istého dodávateľa a vystaviteľa s príslušným číslom. Chýbajúca alebo nejednoznačná faktúra ostáva v detaile označená. Nové načítanie detailu zohľadní aj dodatočne nahraté faktúry. Dobropis je spracovaný bez skladu. Prípadné fyzické vrátenie tovaru a vyrovnanie pohľadávok sa evidujú osobitne.

Prehľady, mesačný graf a rozdelenie podľa splatnosti oddeľujú jednotlivé meny a nákupné/predajné doklady. Bez výslovného kurzu sa nič neprepočítava. Spoločná skalárna suma je `null`, ak výber obsahuje viac mien alebo neznámu menu. `unknown_amount_count` a `unknown_outstanding_count` označujú neúplné finančné údaje; súčet príslušnej skupiny je vtedy neznámy. Dobropisy znižujú čistý súčet v danej mene, nemenia však stav úhrady inej faktúry.

Pri zápočte historického dobropisu s neznámou doterajšou úhradou treba z podkladu zadať už vyrovnanú sumu dobropisu. Formulár ju ponecháva prázdnu. Obe strany zápočtu sa uložia spolu.

## Záznamy platieb

`invoice_payments` obsahuje nemenné záznamy typu `opening`, `payment`, `refund` a `reversal`. Prvá ručná operácia zmrazí známu zdrojovú úhradu ako počiatočný stav. Ak zdroj alebo staršia evidencia neurčuje doteraz zaplatenú sumu, obsluha ju musí výslovne uviesť v `opening_paid_amount`. Samotná stará predvolená značka `unpaid` nie je dôkazom nulovej úhrady. Výslovný zdrojový údaj o nulovej úhrade použiteľný je.

Ďalšie obnovy zdroja zaznamenajú svoje vlastné údaje `source_paid_amount`, `source_payment_status` a `source_paid_at`, ale nemenia ručnú históriu ani zmrazený počiatočný stav. Kým ručná história neexistuje, zmena zdrojovej úhrady zvýši revíziu, aby starší otvorený formulár nemohol nepozorovane vychádzať z iného počiatočného stavu.

Oprava platby pridá opačný záznam s väzbou `reverses_payment_id`. Pôvodný záznam zostáva čitateľný. Ten istý záznam možno opraviť iba raz; počiatočný stav a samotnú opravu nemožno týmto tlačidlom zrušiť. Každá operácia musí zachovať uhradený zostatok medzi nulou a sumou príslušného dokladu. Preplatky, cudzie meny a automatické párovanie platieb z banky nie sú súčasťou tejto evidencie.

Tlačidlo **Zaznamenať alebo opraviť úhradu** umožňuje zmenu oboma smermi cez túto históriu. Pri faktúre 100 EUR so známou nulovou úhradou záznam platby 100 EUR vytvorí stav „uhradená“. Oprava chybného záznamu s povinným dôvodom vráti zostatok na 100 EUR a stav „neuhradená“; overenú náhradnú úhradu možno zaznamenať znovu. Skutočne vrátené peniaze sa zapisujú ako `refund`. Oprava omylu a reálne vrátenie peňazí tak zostávajú rozlíšené. Žiadna z týchto operácií nevymazáva pôvodné záznamy.

Spracovanie dokladu bez skladového pohybu je samostatná operácia a nepotvrdzuje jeho úhradu. Archivovaný doklad ponecháva úhrady a originál, ale pred novou úhradou alebo úpravou metadát ho treba obnoviť. Presný výsledok už dokončenej platby možno načítať alebo zopakovať podľa pôvodného UUID aj po archivácii. Bežný prehľad a kalendár nezahŕňajú archivované doklady; zobrazia sa pri výslovnom `include_archived=true`.

## API a opakovanie

Všetky cesty `/invoices` vyžadujú existujúci prístup obsluhy a vracajú `Cache-Control: no-store`. Finančné mutácie používajú aktuálnu `payment_revision`; kontrola a zápis prebehnú pod zámkom toho istého dokladu.

| Metóda a cesta | Význam |
|---|---|
| `POST /invoices/{id}/payments` | `request_id`, `expected_revision`, `kind` (`payment`/`refund`), kladné `amount` ako reťazec, `paid_at` s časovým pásmom, poznámka a prípadný počiatočný stav. Znamienko zápisu určí typ dokladu a operácie. |
| `POST /invoices/{id}/payments/{payment_id}/reverse` | Nové UUID, aktuálna revízia a poznámka; pridá opačný záznam. |
| `GET /invoices/{id}/payment-operations/{request_id}` | Pôvodná uložená odpoveď dokončenej operácie. |
| `PATCH /invoices/{id}` | Revíziou chránená oprava povolených metadát. |
| `GET /invoices/{id}` | `finance`: sumy, odvodený stav, splatnosť, revízia, neistoty a história úhrad. |
| `GET /invoices` a `/invoices/stats` | Filter `direction=purchase|sale`, skupiny `totals_by_currency`, mesačné údaje `monthly` a zostatky `aging`. Predvolený smer je nákup. |

UUID označuje jednu konkrétnu operáciu. Presné zopakovanie vracia pôvodnú odpoveď aj po ďalších úhradách, bez ďalšieho zápisu. Zmenený obsah s rovnakým UUID skončí konfliktom. Pri strate odpovede klient zachová UUID aj obsah; najskôr načíta uložený výsledok a až potom môže výslovne zopakovať tú istú operáciu. Chýbajúci výsledok čítania sám osebe neoprávňuje na nové UUID.

Klient pred odoslaním overí uloženie rozpracovaného UUID a celého obsahu v úložisku prehliadača. Ak uloženie alebo spätné načítanie nefunguje, nič neodošle. Obnovenie a opakovanie patria tomu istému prihlásenému používateľovi; po zmene účtu sa pôvodná operácia automaticky nepreberá.

Ani odpoveď HTTP 200 sama nepotvrdzuje správny výsledok. Klient kontroluje ID faktúry, pôvodné UUID, nasledujúcu revíziu a tvar finančného výsledku. Neúplná odpoveď alebo odpoveď patriaca inej operácii ponechá rozpracovanú požiadavku na overenie; nevytvorí náhradnú platbu s novým UUID.

`known_unapplied=true` označuje preukázané odmietnutie aktuálnej operácie pred zápisom, napríklad zmenenú revíziu. Pri konflikte UUID sa tento príznak neuvádza ako pravdivý, pretože pod daným UUID už mohla byť uložená iná operácia. Staršie priame prepínanie `PATCH /invoices/{id}/payment` vracia `invoice_payment_ledger_required`; nemôže obísť históriu úhrad.

## Nové nahratia, kontrola a hromadná úhrada

Bežné nahratie dodávateľskej faktúry bez údajov o úhrade predvolí **Neuhradené**. Platí to aj pri prvom priradení originálu k zhodnej hlavičke bez údajov o úhrade. Pri nahrávaní starých dokladov označte **Historické doklady dodávateľa**. Chýbajúca úhrada zostane na overenie. Opakované nahratie toho istého originálu voľbu nemení.

Pri pridávaní samotných hlavičiek zo zoznamu sa posudzuje každý riadok osobitne. Faktúra bez údajov o úhrade dostane stav **Neuhradené**, ak je v deň pridania v Bratislave už vystavená a ešte neprekročila splatnosť. Vrátane oboch hraničných dní. Pri chýbajúcej splatnosti alebo mimo tohto obdobia ostáva úhrada na overenie. Doložená čiastočná alebo úplná úhrada má prednosť. Staršie záznamy sa hromadne nemenia.

### Plán úhrad dodávateľom

Prehľad a kalendár rátajú kladné zostatky v každej mene samostatne. Pri faktúre so známou sumou s DPH a menou bez dokladu o úhrade plán počíta s celou sumou. Stav **Potrebné overenie** ostáva viditeľný a suma je označená ako odhad. Ak je na ručnú kontrolu označená faktúra na 100 EUR s evidovanou úhradou 30 EUR, odhad je 70 EUR. Pred zaplatením overte skutočný zostatok. Plán nevytvára úhrady, nemení účtovný export ani neoprávňuje hromadnú úhradu neoverenej položky.

Pri nezistenej sume alebo mene, rozpore v úhradách či údaji o zaplatení bez sumy sa odhad nepoužije. Prehľad uvedie počet nezapočítaných dokladov. Ak chýbajú všetky zostatky, zobrazí pomlčku. Bez splatnosti sa faktúra započíta len do prehľadu. Dobropis zníži platbu za konkrétnu faktúru až po zápočte. Filtre stavu úhrady a oneskorenia zachovávajú evidovaný stav.

API oddeľuje plán položky (`planned_outstanding_amount`, `estimated`) od potvrdeného `outstanding_amount`. Prehľad pridáva k nákupom `totals_by_currency[].plan` a `planned_aging`. Kalendár zahŕňa odhady v súčtoch za deň, týždeň, mesiac a vybrané obdobie. Ich výšku a počet uvádza v `estimated_amount` a `estimated_count`. Sumy bez možnosti odhadu počíta osobitne v `unknown_count`.

Spôsob úhrady sa ukladá ku konkrétnemu záznamu v histórii. Podporuje Hotovosť, Karta SLSP, Karta TB, Prevod SLSP a Prevod TB. Pri označených dokladoch operátor potvrdí jeden dátum a prípadne spôsob úhrady. Každá platba má vlastný neuhradený zostatok a menu. Uhradené, neoverené, archivované doklady a dobropisy sú v prehľade preskočených položiek. Dávka je transakčná a opakovanie pôvodnej požiadavky obnoví jej výsledok.

## Overenie

`test_invoice_finance.py` pokrýva centové zaokrúhlenie, nulové hodnoty, neznámu sadzbu/úhradu, viaceré meny, čiastočné úhrady a oba zdrojové zápisy dobropisu. `test_invoice_finance_db.py` overuje PostgreSQL transakcie, súbeh, UUID, revízie, zmrazenie počiatočného stavu, opravy a zákaz úprav histórie. `test_invoice_routes.py` overuje prístup obsluhy, bezpečné chybové odpovede a rozhrania. Databázové prípady vyžadujú izolovanú lokálnu databázu `*_catalog_test`; ich preskočenie nie je potvrdením funkčnosti migrácie.

## Zápočet dobropisu

Pri zápise úhrady nákupnej faktúry vyber dobropis rovnakého dodávateľa, vystaviteľa a meny. Zadaj dátum a sumu celého alebo čiastočného zápočtu. Hub uzamkne oba doklady, overí revízie a disponibilné zostatky a zapíše obidve strany v jednej transakcii. História obsahuje odkaz na druhý doklad. Oprava ktorejkoľvek strany vráti obe cez prepojené opravné zápisy. Pôvodný identifikátor operácie umožňuje načítať výsledok po strate odpovede.

## Supplier statement reconciliation (HUB-033)

Both the row preview and the comparison show the supplied payment fields before the operator chooses a source. Comparing a list saves nothing. For sources other than B2B, saving the coverage list discards payment fields.

In **Kontrola a doplnenie**, save the supplier list with B2B as its source. Validated payment statuses, paid or outstanding amounts stay in invoice_progress_lists.entries, independently of invoice_payments and the opening balance. Free-form clipboard data is dropped. A uniquely matching active invoice shows the latest observation, original currency, remaining amount, status and verification date. Changed amount, currency or balance triggers a warning. A missing Hub settlement remains unverified. Saving an observation never posts or changes a payment. Refresh by saving the next supplier statement. No new scheduled checks run.
