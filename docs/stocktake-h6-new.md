# H6 · Nová skladová karta po prechode

**Pravidlo je predvolene vypnuté.** Nasadenie kódu ani samotné prijatie inventúry ho nezapnú. Dovtedy platí [doterajší začiatok evidencie](stock-tracking.md).

## Čo uvidí obsluha

| Prípad | Výsledok v zvolenom sklade |
| --- | --- |
| Na karte A sme spočítali 2 ks. Pridáme EAN a pripojíme k nej BIKETREK aj xTrek. | Naďalej 2 ks. |
| Staršia karta nemá overený počet. | Otáznik zostáva na kontrolu. |
| Po prechode vytvoríme novú skladovú kartu C. | Potvrdených 0 ks. Žiadny príjem, nákupná cena ani nákupná vrstva. |
| Na C prijmeme 2 ks po 5 € bez DPH. Znova odošleme tú istú príjemku. | 2 ks, hodnota 10 €, jeden príjmový pohyb. |
| Založíme službu alebo skupinu variantov. | Evidencia patrí jednotlivým skladovým variantom. Služba a názov skupiny nemajú vlastnú zásobu. |

V **Sklade** vyberte správny sklad a filter **Potvrdené položky**. Nulové karty sa vo filtri **Fyzicky skladom** nezobrazujú. Ak po prechode nájdete zabudnutý kus, novú kartu treba ešte prepočítať a potvrdiť cez opravu množstva. Skutočnú novú dodávku zaevidujte príjmom.

## Zapnutie pri ostrom prechode

1. V I7 skontrolujte prijatie úplnej inventúry dvoma rôznymi účtami, zálohu, vyriešenie výnimiek a osobitne schválené nuly starších kariet. Toto pravidlo žiadnu staršiu kartu spätne nemení.
2. Po výslovnom schválení prechodu na spoločný sklad pozastavte zakladanie kariet vrátane importov. Zaznamenajte čas prechodu a skontrolujte karty vytvorené od začiatku inventúry. Pri nesúbežnom reštarte by časť kariet mohla vzniknúť ešte v starom režime.
3. V konfigurácii všetkých procesov zakladajúcich karty nastavte spolu `NEW_CARD_ZERO_STOCKTAKE_ID` na UUID prijatej úplnej inventúry a `NEW_CARD_ZERO_WAREHOUSE` na presný kód jej aktívneho skladu. Po reštarte overte rovnakú konfiguráciu vo všetkých procesoch. Pravidlo sa týka jediného skladu. Nastavenia prenosov na e-shopy zostávajú samostatné.
4. Pri prvej skutočne novej skladovej karte overte nulu, chýbajúcu poslednú nákupnú cenu a prázdnu históriu príjmov. Skontrolujte aj jednu existujúcu kartu po pripojení druhého webu. Až po kontrole obnovte hromadné zakladanie kariet.

Pri chybnom sklade, neúplnej konfigurácii, chýbajúcom schválení alebo zálohe, obnovenej inventúre či blokácii skladu Hub odmietne založenie novej skladovej karty. Pri odstavení pravidla pozastavte zakladanie, odstráňte obe nastavenia a reštartujte dotknuté procesy. Už založené karty, ich nuly a neskoršie príjmy ostanú zachované. Obnova inventúry vracia len jej vlastné schválené zmeny.

## Technická kontrola

Služba `new_card_tracking.add_new_cards` prijíma len nové objekty bez ID. Používa ju ručný editor, uloženie importu do Hubu, registrácia položiek Upgates, vytvorenie karty zo zdroja Atomer a oprava identity sesterského variantu. Údaje z e-shopov sa nepoužijú ako vlastné množstvo ani cena. Po zapnutí majú označené súpravy a neúplné skupiny variantov Upgates pred založením novej karty konflikt identity na kontrolu.

Založenie karty a jej začiatok evidencie sú v jednej transakcii. Zámky chránia schválenie pred súbežnou obnovou a sklad pred zápisom počas blokácie. Register `stock_tracking` má zdroj `new_card_zero`, ID prijatia inventúry a operátora `system:new_card_zero`. Vznikne prázdna bilancia a stav FIFO. Začiatok evidencie zároveň chráni typ položky a skladovú jednotku pred dodatočnou zmenou, preto ich overte pri zakladaní.

Scenáre v `api/tests/test_new_card_tracking_db.py` používajú samostatné schémy na lokálnom PostgreSQL v databáze s príponou `_catalog_test`, skúšobné doklady a lokálne údaje oboch e-shopov. Nevyžadujú prístup do živej databázy ani zápis do e-shopov.
