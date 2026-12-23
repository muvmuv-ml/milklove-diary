-- MilkLove日记 手机推送：Supabase SQL Editor 全选粘贴运行一次
-- 建订阅表 + 状态表，并设定时任务每 2 分钟检查新动态自动推送。
create table if not exists public.push_subscriptions(
  endpoint text primary key,
  subscription jsonb not null,
  lang text not null default 'zh',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create table if not exists public.push_state(
  id int primary key check (id = 1),
  vapid_public text,
  vapid_private text,
  last_notified_url text,
  last_check timestamptz
);
-- 只允许服务器端（Edge Function 的 service role）读写，粉丝端拿不到订阅名单
alter table public.push_subscriptions enable row level security;
alter table public.push_state enable row level security;
-- 必须给 service_role 表权限：RLS 绕过不等于有 GRANT，缺了这句 Edge Function 会报
-- "permission denied for table push_subscriptions"，且 VAPID 密钥存不进去、每次调用都换新密钥
grant all on public.push_subscriptions, public.push_state to service_role;

create extension if not exists pg_cron;
create extension if not exists pg_net;

-- 每 2 分钟调用推送函数检查 data.json 有没有新动态（有才推，没有不打扰）
select cron.unschedule('milklove-push-check')
where exists (select 1 from cron.job where jobname = 'milklove-push-check');
select cron.schedule(
  'milklove-push-check',
  '*/2 * * * *',
  $$
  select net.http_post(
    url := 'https://sumdpncdeudpripkuwcu.supabase.co/functions/v1/push-notify',
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'Authorization', 'Bearer sb_publishable_ET7iOvcbMGLVYdC0XoGu8Q_S0ARFLFP',
      'apikey', 'sb_publishable_ET7iOvcbMGLVYdC0XoGu8Q_S0ARFLFP'
    ),
    body := '{"action":"check"}'::jsonb
  );
  $$
);
