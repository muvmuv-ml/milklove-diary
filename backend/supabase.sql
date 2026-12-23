-- MilkLove日记 周边共享墙：Supabase SQL Editor 全选粘贴运行一次
create extension if not exists pgcrypto;
create table if not exists public.merch_posts(
  id uuid primary key default gen_random_uuid(),
  name text not null check (char_length(name) between 1 and 60),
  note text not null default '' check (char_length(note) <= 140),
  image_path text not null,
  delete_token uuid not null,
  created_at timestamptz not null default now(),
  -- 禁止买卖：名称/备注含交易词直接拒绝入库
  constraint no_selling check ((name||' '||note) !~* '(出售|售价|价格|多少钱|私聊|加微信|支付宝|转账|代购|拼单|sell|selling|for sale|price|buy now|dm me|ขาย|ราคา|สั่งซื้อ)')
);
alter table public.merch_posts enable row level security;
-- Data API 表权限（建项目时未勾自动授权则必须手动给，否则 42501 permission denied）
grant select, insert on public.merch_posts to anon;
grant select, insert on public.merch_posts to authenticated;
drop policy if exists "anyone can read merch" on public.merch_posts;
create policy "anyone can read merch" on public.merch_posts for select to anon using (true);
drop policy if exists "anyone can share merch" on public.merch_posts;
create policy "anyone can share merch" on public.merch_posts for insert to anon with check (true);
-- 不给 anon 直接 update/delete；本人凭 delete_token 走 RPC 删自己的
create or replace function public.delete_merch(post_id uuid, token uuid)
returns void language plpgsql security definer set search_path=public as $$
begin
  delete from public.merch_posts where id=post_id and delete_token=token;
end $$;
revoke all on function public.delete_merch(uuid,uuid) from public;
grant execute on function public.delete_merch(uuid,uuid) to anon;
-- 图片桶：公开读、匿名传、限 jpg/png/webp、单张 2MB
insert into storage.buckets(id,name,public,file_size_limit,allowed_mime_types)
values('merch','merch',true,2097152,array['image/jpeg','image/png','image/webp'])
on conflict(id) do update set public=true,file_size_limit=2097152,
  allowed_mime_types=array['image/jpeg','image/png','image/webp'];
drop policy if exists "anyone can view merch images" on storage.objects;
create policy "anyone can view merch images" on storage.objects
  for select to anon using (bucket_id='merch');
drop policy if exists "anyone can upload merch images" on storage.objects;
create policy "anyone can upload merch images" on storage.objects
  for insert to anon with check (bucket_id='merch');
