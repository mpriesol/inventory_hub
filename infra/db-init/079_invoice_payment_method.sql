-- Preserve historical cash payments and distinguish cash paid on delivery.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'invoice_payments'::regclass
                 AND conname = 'ck_invoice_payment_method_with_cod') THEN
    ALTER TABLE invoice_payments
      ADD CONSTRAINT ck_invoice_payment_method_with_cod
      CHECK (method IN ('cash', 'cod_cash', 'card_slsp', 'card_tb', 'transfer_slsp', 'transfer_tb'));
    ALTER TABLE invoice_payments DROP CONSTRAINT IF EXISTS invoice_payments_method_check;
  END IF;
END $$;
