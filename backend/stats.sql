-- MilkLove日记 访问统计：Supabase SQL Editor 全选粘贴运行一次
-- 轻量计数，不记 IP、不记姓名、不记设备信息。
-- 前端本地生成随机 ID，SHA-256 哈希后上报；表里只有日期 + 哈希 + 打开次数。
-- 粉丝端不显示统计；anon 只能调用 record_visit 写入，不能读表。
create table if not exists public.visit_stats(
  day date not null,
  device_hash text not null check (device_hash ~ '^[a-f0-9]{64}$'),
  opens int not null default 0 check (opens >= 0),
  first_seen timestamptz not null default now(),
  last_seen timestamptz not null default now(),
  primary key (day, device_hash)
);
alter table public.visit_stats enable row level security;
-- 不给 anon/authenticated 任何表权限；写入只走下面的 security definer 函数
revoke all on public.visit_stats from anon, authenticated;
grant all on public.visit_stats to service_role;

create or replace function public.record_visit(p_hash text)
returns void language plpgsql security definer set search_path=public as $$
begin
  if p_hash is null or p_hash !~ '^[a-f0-9]{64}$' then
    return;
  end if;
  insert into public.visit_stats(day, device_hash, opens)
  values ((now() at time zone 'Asia/Shanghai')::date, p_hash, 1)
  on conflict (day, device_hash)
  do update set opens = public.visit_stats.opens + 1, last_seen = now();
end $$;
revoke all on function public.record_visit(text) from public;
grant execute on function public.record_visit(text) to anon, authenticated;

-- 只读汇总接口（2026-12-24 Kim 要求不用邮箱验证码直接查）：
-- 只返回汇总数字、不返回 device_hash，排除测试 hash（64 个 a）。
-- 注意：anon 可调用 = 任何人可看汇总数字（无个人信息）；粉丝端页面不显示。
create or replace function public.get_visit_stats()
returns jsonb language sql security definer set search_path=public as $$
  with rows as (
    select * from public.visit_stats where device_hash <> repeat('a',64)
  ), today as (
    select (now() at time zone 'Asia/Shanghai')::date as d
  )
  select jsonb_build_object(
    'today', (select d from today),
    'todayOpens', coalesce((select sum(opens) from rows, today where day = today.d),0),
    'todayDevices', (select count(*) from rows, today where day = today.d),
    'devicesTotal', (select count(distinct device_hash) from rows),
    'opensTotal', coalesce((select sum(opens) from rows),0),
    'days', coalesce((select jsonb_agg(x order by x.day desc) from (
      select day, sum(opens) as opens, count(*) as devices
      from rows group by day order by day desc limit 30) x), '[]'::jsonb)
  );
$$;
revoke all on function public.get_visit_stats() from public;
grant execute on function public.get_visit_stats() to anon, authenticated;

-- 看数字（Kim 问时助手直接调 get_visit_stats / push-notify visitStats，不用邮箱）：
-- 每日打开数 + 独立设备数：
--   select day, sum(opens) as opens, count(*) as devices
--   from public.visit_stats group by day order by day desc limit 30;
-- 累计独立设备数（粗略总人数）：
--   select count(distinct device_hash) as devices_total, sum(opens) as opens_total
--   from public.visit_stats;
