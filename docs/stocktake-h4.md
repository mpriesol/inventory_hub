# H4 – Ako skontrolovať výdaj pri predaji

**Jeden fyzický odber má mať jediný zdroj výdaja.** Pri vyzdvihnutí webovej objednávky pracujte s pôvodnou objednávkou. Druhý predaj na kase môže odpočítať tie isté kusy znova. Počas skúšky prejdite iba príklady nižšie, v ostrom Hube nič nepotvrdzujte.

## Čo overiť pri každom predaji

V [Histórii pohybov](https://hub.biketrek.sk/stock/movements) skontrolujte sklad a obdobie. Vyhľadajte číslo objednávky alebo výdajky a potom aj presný kód variantu. Porovnajte doklad, čas, počet kusov a zostatok. Ak už príslušný úbytok vidíte, **ďalší výdaj vynechajte**. Pri dvoch číslach dokladov, nejasnej zhode alebo nedokončenom prenose zastavte zápis a dajte preveriť oba doklady. Samotná rezervácia nevytvára fyzický pohyb.

| Odkiaľ pochádza predaj | Kde ho overiť | Kedy zapísať ručne |
|---|---|---|
| Priamy predaj cez pokladňu BIKETREK | [Objednávka BIKETREK](https://hub.biketrek.sk/orders/stock?shop=biketrek) podľa čísla predaja z Upgates. V histórii hľadajte **Výdaj predaja**. | Pri ručnom výdaji až po odovzdaní tovaru a kontrole, že ešte nebol vydaný. Ak doklad pokladne v Upgates chýba, postup zastavte. |
| BIKETREK cez web vrátane odberu na kase | Tá istá stránka, vždy **pôvodné číslo webovej objednávky**. | Pri ručnom výdaji po vyzdvihnutí alebo odoslaní celej objednávky. Platba ani pripravený balík samy osebe nestačia. |
| xTrek cez Atomer | [xTrek – Sklad](https://hub.biketrek.sk/xtrek/stock) → **Automatický prenos s fakturačným skladom**. Overte dodávateľa, kartu, smer **Atomer → Hub**, ID dokladu a výsledok **Zaúčtované**. V histórii hľadajte **Korekcia výdajom**, autor `atomer-warehouse-sync`. Zobrazená referencia spája ID skladu a pohybu. | Pre objednávku z Atomeru chýba v Hube ručný výdaj viazaný na predaj. Pri režime **Iba Hub**, karte mimo prenosu alebo nepotvrdenej výdajke poznačte objednávku, výdajku, variant a počet na kontrolu. Nezakladajte druhý predaj ani ručnú opravu stavu. |

[Objednávky xTrek](https://hub.biketrek.sk/xtrek/orders) načítavajú XML z Atomeru bez rezervácie a odpisu. Automatický prenos preberá iba výdajky z fakturačného skladu All4Net pre zahrnuté karty. Ak objednávka xTrek skutočne vznikla v **Upgates**, použite [pôvodnú objednávku xTrek](https://hub.biketrek.sk/orders/stock?shop=xtrek) podľa postupu nižšie. Samotná voľba xTrek v tomto formulári nečíta Atomer.

## Ručný výdaj z Upgates po spustení skladu

1. V [Nastaveniach skladu](https://hub.biketrek.sk/settings/stock) načítajte nastavenia daného e-shopu. **Ručne po kontrole** vyžaduje ručné potvrdenie každej operácie. **Automatické rezervácie a uvoľnenia** ponechávajú výdaj na obsluhe. Pri **Automatických rezerváciách a výdajoch** počkajte na výsledok. Chybu, pauzu či staršiu objednávku pred začiatkom evidencie dajte preveriť.
2. Na stránke objednávky overte uložené pravidlá. Stav **Predajňa / Kasa** vydáva tovar iba pri priradení výdaja. Pri stave **Prijatá** s pravidlom rezervácie môže pokladňa vydať, ak je predaj v zdroji zaplatený a dokončený. Pre web skontrolujte najmä **Vyzdvihnutá** a **Odoslaná**.
3. Pri ručnom postupe zadajte presné pôvodné číslo a zvoľte **Načítať objednávku a pripraviť kontrolu**. Náhľad sa uloží v Hube. Overte operáciu, sklad, varianty, počty, rezervácie a vylúčené položky. Pri nesprávnom variante, čiastočnom odbere alebo chýbajúcom tovare zastavte zápis.
4. Iba pri skutočnom odovzdaní všetkých skladovaných položiek potvrďte kontrolu aj odovzdanie a zvoľte **Overiť objednávku a potvrdiť skladový zápis**. Výsledok overte v histórii. Ak sa stratí odpoveď, použite **Obnoviť kontroly uložené v Hube** a **Načítať výsledok z Hubu** podľa ID pôvodného náhľadu.

## Dva doklady na skúšku bez predaja

Oba príklady začínajú tromi bundami bez iných rezervácií a karantény.

| Ukážkový doklad | Čo sa stalo | Fyzicky | Rezervované | Voľné |
|---|---|---:|---:|---:|
| KASA-01 | Zákazník si kúpil a prevzal jednu bundu. Aj po opakovanej kontrole dokladu zostal jediný výdaj. | 2 | 0 | 2 |
| WEB-02 | Jedna bunda je objednaná a rezervovaná | 3 | 1 | 2 |
| WEB-02 | Zákazník ju prevzal na kase pod pôvodným číslom. Opätovné spracovanie webovej objednávky stav nezmenilo. | 2 | 0 | 2 |
| WEB-02 | Čo by sa stalo, keby zákazník zrušil objednávku ešte **pred** prevzatím? | 3 | 0 | 3 |

Pri zrušení pred odberom uvoľnite rezerváciu bez príjmu. Po výdaji sa storno rieši osobitne, vratka vyžaduje fyzické prevzatie tovaru.

## Čo zostáva pred ostrým štartom

Kontrola kódu a izolované skúšky nepotvrdzujú aktuálne zapnuté režimy v produkcii. **H4 zostáva otvorená**, kým sa neoveria tieto body.

- Pri oboch e-shopoch skontrolovať sklad, režim, začiatok spracovania, prípadnú pauzu a pravidlá stavov. Pri xTrek navyše overiť zdroj objednávok, zapnutie prenosu, zahrnuté karty a výsledky výdajok.
- Na ukážke odberu potvrdiť, či kasa zachováva pôvodnú objednávku. Ak vytvorí samostatný predaj, pred automatickým výdajom prepojiť doklady a zablokovať druhý odpis. Pri rovnakom tovare a dvoch odlišných dokladoch skúška ukázala pokles z 3 na 2 a potom na 1.
- Pre xTrek určiť jediný zdroj každého výdaja. Pre predaje bez prevzatej výdajky doplniť kontrolovaný ručný výdaj viazaný na pôvodný doklad, s kontrolou skoršieho aj neskoršieho prenosu a pokladne. Overiť obe poradia. Výdaj v Hube pred príchodom výdajky vyvolal kontrolu. Výdajka z Atomeru nasledovaná samostatným pokladničným dokladom znížila stav z 5 na 4 a potom na 3.

Ručná [oprava množstva](stock-adjustments.md) slúži na zaznamenanie fyzického prepočtu. Nevybaví objednávku ani neuvoľní jej rezerváciu. Podrobnosti sú v [spracovaní objednávok](order-workflows.md) a [prenose z Atomeru](atomer-availability.md).

Regresné skúšky na izolovanom PostgreSQL overujú pôvodné ID pohybu pri opakovaní odberu (`test_web_pickup_processed_at_register_then_replayed_as_web_issues_once`) a zastavenie prichádzajúcej výdajky po skoršom výdaji v Hube (`test_native_issue_after_hub_sale_requires_review_without_second_debit`).
