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

-- 看数字（Kim 问时在 SQL Editor 跑，或让助手代查）：
-- 每日打开数 + 独立设备数：
--   select day, sum(opens) as opens, count(*) as devices
--   from public.visit_stats group by day order by day desc limit 30;
-- 累计独立设备数（粗略总人数）：
--   select count(distinct device_hash) as devices_total, sum(opens) as opens_total
--   from public.visit_stats;
