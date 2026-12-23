# 周边共享后台（Supabase 免费版）

前端已接入：`index.html` 里 `SUPABASE={url:"",anonKey:"",bucket:"merch"}`，
填上 url + anonKey 后，粉丝上传周边图所有人可见；没填时退回本机保存。

## Kim 只需做一次（约 5 分钟，免费、无需绑卡）
1. 打开 https://supabase.com ，用 GitHub 账号登录（muvmuv-ml 那个）。
2. New project，名字填 `milklove-diary`，设一个数据库密码（自己记好），地区选 Singapore，Create。
3. 左侧 SQL Editor → New query，把同目录 `supabase.sql` 全文粘贴 → Run。
4. 左侧 Project Settings → API，复制 Project URL 和 anon public key，发给 Muv。
5. Muv 填进 index.html 并上传 GitHub，共享墙即开启，Kim 不用再管。

## 规则
- 只分享、不买卖：前端 + 数据库双重拦截交易词（出售/价格/私聊/微信/sell/price/ขาย 等）。
- 粉丝免登录上传/查看；只能删自己发的那条（本机存删除令牌）。
- 站主审核：Supabase 后台 Table Editor → merch_posts 可删任意条；Storage → merch 可删图。

## 免费额度（2026-12 查）
- 数据库 500MB、文件存储 1GB、流量 5GB/月、单文件上限 50MB（本站限 2MB，上传前已压缩到约 900px）。
- 缺点：约一周没人访问项目会暂停，需进后台点恢复；有人用就不会停。
- 对比：Firebase 存图需 Blaze 绑卡，已排除；Cloudflare Workers+D1+R2 额度更大（R2 10GB），但需连 Cloudflare 账号且 R2 要绑卡，暂作备选。
