-- Run once in Supabase SQL Editor for persistent paper stop-loss orders.
ALTER TABLE public.paper_trades
ADD COLUMN IF NOT EXISTS stop_loss numeric(14,2);

COMMENT ON COLUMN public.paper_trades.stop_loss IS
'Optional stop-loss trigger price in INR for BUY paper trades';
