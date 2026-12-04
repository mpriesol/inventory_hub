# Lasting Sport v Hube

Dodávateľ má kód `lasting`. V registri výrobcov používajte **Lasting** s prefixom `LA`. Existujúce SKU sa pri pripájaní dodávateľa nemenia. Nový SKU vyžaduje overený výrobný kód podľa [pravidiel SKU](sku-policy.md).

## Faktúry a príjem

Vo **Faktúry → Pridať faktúru** možno nahrať pôvodný ISDOC alebo pôvodné Lasting PDF s jednou vloženou prílohou ISDOC. Obe formy overuje ten istý parser podľa českého IČO a IČ DPH Lasting Sport. Faktúra musí byť v EUR. Sken, dodací list alebo PDF bez vloženého ISDOC nemá overený podklad pre príjem. Pravidlá pre iných dodávateľov vrátane ISDOC prílohy Vavrys sa nemenia.

Pri faktúre v cudzej mene používa parser EUR polia `*Curr`. Nákupná cena bez DPH vychádza z fakturovanej sumy riadka po zľave a z množstva. Zachováva dodávateľský kód, EAN, kusy a páry. V archíve zostáva aj zúčtovaná doprava a doložená uhradená záloha. Do príjmu vstupuje len tovar. Evidencia úhrady vychádza z doloženej zálohy, údaj `PaymentMeans/PaidAmount` sám nepotvrdzuje úhradu zvyšnej sumy.

PDF aj ISDOC s rovnakými overenými údajmi patria k jednej faktúre. Archív zachová nahrané originály a príjem overuje ten istý uložený podklad. Pri inom čísle sa podklad vyhodnotí samostatne. Pri zmene potvrdených fakturačných údajov rovnakého čísla sa nahratie odmietne. Nahratie pripraví podklad, fyzické množstvá vzniknú až po potvrdení príjmu.

## Feed a B2B

Lasting B2B zobrazuje v **Přehled** samostatné odkazy **Produktový feed XML** a **Skladový feed XML**. Adresy s prístupovým kľúčom patria do chránených nastavení dodávateľa. Po uložení produktového zdroja použite v katalógu **Získať pôvodný feed** a [mapovanie zdrojových polí](product-feed-mapping.md). Pred plánovaným čítaním skladu treba overiť samostatný formát množstiev a identitu variantov. Cenník v EUR používajte po potvrdení, čo označuje stĺpec EUR. Odporúčaná predajná cena, nákupná ponuka a fakturovaný FIFO náklad sú odlišné údaje.

Lasting poskytuje faktúry pri podporovaných objednávkach cez **Historie objednávek → Historie B2B → Detail**. Automatické sťahovanie z účtu vyžaduje overený odkaz na faktúru v detaile konkrétnej objednávky a samostatné serverové B2B prihlásenie. Použiteľný postup v Hube je nahratie stiahnutého originálu.
