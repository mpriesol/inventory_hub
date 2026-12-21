# Lasting Sport v Hube

Dodávateľ má kód `lasting`. V registri výrobcov používajte **Lasting** s prefixom `LA`. Existujúce SKU sa pri pripájaní dodávateľa nemenia. Nový SKU vyžaduje overený výrobný kód podľa [pravidiel SKU](sku-policy.md).

## Faktúry a príjem

Vo **Faktúry → Pridať faktúru** možno nahrať pôvodný ISDOC alebo pôvodné Lasting PDF s jednou vloženou prílohou ISDOC. Obe formy overuje ten istý parser podľa českého IČO a IČ DPH Lasting Sport. Faktúra musí byť v EUR. Sken, dodací list alebo PDF bez vloženého ISDOC nemá overený podklad pre príjem. Pravidlá pre iných dodávateľov vrátane ISDOC prílohy Vavrys sa nemenia.

Pri faktúre v cudzej mene používa parser EUR polia `*Curr`. Nákupná cena bez DPH vychádza z fakturovanej sumy riadka po zľave a z množstva. Zachováva dodávateľský kód, EAN, kusy a páry. V archíve zostáva aj zúčtovaná doprava a doložená uhradená záloha. Do príjmu vstupuje len tovar. Evidencia úhrady vychádza z doloženej zálohy, údaj `PaymentMeans/PaidAmount` sám nepotvrdzuje úhradu zvyšnej sumy.

PDF aj ISDOC s rovnakými overenými údajmi patria k jednej faktúre. Archív zachová nahrané originály a príjem overuje ten istý uložený podklad. Pri inom čísle sa podklad vyhodnotí samostatne. Pri zmene potvrdených fakturačných údajov rovnakého čísla sa nahratie odmietne. Nahratie pripraví podklad, fyzické množstvá vzniknú až po potvrdení príjmu.

## Feed a B2B

Od 21. 12. 2026 je pre vlastný produktový XML feed Lastingu potvrdené pole `SHOPITEM/VARIANT/VARIANT_CODE` ako výrobný kód predajného variantu. Napríklad `AMA-001` z poľa `CODE` určuje skupinu a z `AMA-001S` vzniká pri splnení pravidiel nová karta `LA-AMA-001S`. Potvrdenie sa nevzťahuje na skladový feed, cudzie katalógy ani ľubovoľný stĺpec s podobným názvom.

Spoločné párovanie najprv hľadá existujúcu kartu. Pri novom výrobnom kóde overí pôvodný spracovaný XML riadok podľa dodávateľa, feedu, behu, ID ponuky a odtlačku. Musí súhlasiť výrobca, názov, skupina, kód variantu, platný EAN, veľkosť a farba. Pri samostatnej ponuke sú osi pevné parametre. Chýbajúci riadok alebo rozdiel zastaví použitie tohto dôkazu. Pred zápisom sa kontrola opakuje a pôvod kódu zostane evidovaný pri SKU. Založenie nevytvára skladový pohyb ani nič neposiela do e-shopu.

Lasting B2B zobrazuje v **Přehled** samostatné odkazy **Produktový feed XML** a **Skladový feed XML**. Adresy s prístupovým kľúčom patria do chránených nastavení dodávateľa. Katalóg číta `SHOP/SHOPITEM/VARIANT`, používa overené kódy a EAN jednotlivých variantov a zoskupuje ich podľa nadradeného kódu. Zmysluplný výber vychádza z uvedených veľkostí a farieb. Rodiny s nejednoznačnou voľbou treba pred importom skontrolovať. Darčekové poukazy sú mimo fyzického katalógu. České texty zostávajú zdrojom na slovenskú prípravu.

Sklad používa iba samostatné `SHOP/SHOPITEM/QUANTITY` pre presný dodávateľský `CODE`. Nula je výslovný stav, chýbajúci alebo neplatný počet je neznámy alebo zamietnutý. Katalógová položka bez pozorovania skladu nemá potvrdenú dostupnosť. Čítanie dostupnosti využíva existujúce intervaly a politiku pri chýbajúcich položkách. Odosielanie do e-shopov sa zapína samostatne.

`PRICE`, `PRICE2` a `MOC` sú zdrojové EUR polia. Na automatické ceny treba potvrdiť druh a bázu cien, následne nastaviť `adapter_settings.catalog.purchase_price_basis` pre `PRICE`, `retail_price_basis` pre `MOC` (`net` alebo `gross`) a overenú cieľovú `adapter_settings.vat_rate`. Cenník v EUR používajte po potvrdení, čo označuje stĺpec EUR. Odporúčaná predajná cena, nákupná ponuka a fakturovaný FIFO náklad sú odlišné údaje.

Lasting poskytuje faktúry pri podporovaných objednávkach cez **Historie objednávek → Historie B2B → Detail**. Automatické sťahovanie z účtu vyžaduje overený odkaz na faktúru v detaile konkrétnej objednávky a samostatné serverové B2B prihlásenie. Použiteľný postup v Hube je nahratie stiahnutého originálu.
