# MilkLove日记 外部版

文件：index.html + data.json + logo.jpg（官方粉绿爱心）。粉丝免登录、手机浏览器打开。
中英泰切换、粉绿配色、横幅「和Milklove长长久久」、落款「由@huuuyiiii03和@peekaboo_977共创」、不露站主名、只写 Milk/Love。

## 部署（需账号连接一次，之后不用 Kim 点同步）
三选一免费托管，连接后由助手部署并随时更新，固定链接不变：
1. Cloudflare Pages（推荐）：*.pages.dev 固定链接，免费额度大。连接：https://agent.meta.ai/connectors/connect/cloudflare
2. Vercel：*.vercel.app 固定链接。连接：https://agent.meta.ai/connectors/connect/vercel
3. GitHub Pages：*.github.io，推仓库自动发布。连接：https://agent.meta.ai/connectors/connect/github
当前状态（2026-12-23 查）：三者均未连接，gh 未登录，所以还不能直接部署。Kim 或 peekaboo 任一账号连接一次即可，粉丝不用账号。

## 更新机制
新动态核实后，助手改 data.json（feed 顶部加一条、updatedAt 改时间）→ 重新部署到同一项目 → 固定链接立刻是新版，粉丝刷新即可。Kim 不用点 Sync。
行程/往期/作品/杂志/书展/个见同理改 data.json 对应数组。

## 监测范围（2026-12-23 起含 X / TikTok，不只 IG）
- Milk：IG @panly.v / X @panlyyy / TikTok @panly.v
- Love：IG @loverrukk / X @loverrukk / TikTok @luvrrukk
- Muv：IG @muvmuv.gmmtv / X @muvmuv_GMMTV / TikTok @muvmuv.gmmtv
- Ditto 官方：X @dittoseries / IG @dittoseries.th
新动态核实后按平台标注来源入 feed（X / TikTok / IG 分开标），再上传同一仓库。

## 国内免翻墙方案（2026-12-23 调研）
当前 GitHub Pages（muvmuv-ml.github.io）在国内访问不稳定，不能保证粉丝免翻墙打开。
- 首选：腾讯云 EdgeOne Pages 镜像同一 GitHub 仓库。免费版可一键开通、支持 Git 部署；用平台默认域名先测国内打开速度。注意默认域名可能带有效期/预览性质，长期固定链接应绑自有域名；加速区域含中国大陆时绑域名需 ICP 备案，不含中国大陆可免备案但国内速度需实测。需 Kim 注册/实名腾讯云并授权 GitHub 仓库一次，之后推送自动部署、不用手动同步。
- 稳定长期：自有域名 + ICP 备案 + 腾讯云 COS/EdgeOne 或阿里云 OSS/CDN。国内最稳，但要买域名、实名、备案（数个工作日至数周）和少量流量费。
- 不推荐：Gitee Pages 已下线；Vercel 国内可用性风险大；Cloudflare Pages/Netlify 无大陆官方节点，只能作海外备用，不能承诺国内免翻墙稳定打开。
- 周边共享墙仍走 Supabase（首尔区），国内粉丝上传/看图速度也需在 EdgeOne 镜像上线后实测；若不稳，再迁国内对象存储/云开发。

## 直播提醒板块（2026-12-24 Kim 要求）
- 首页有「📺 直播提醒」板块：数据在 data.json 的 `lives` 数组，每条含 title/titleEn/titleTh、desc/descEn/descTh、start（ISO 带时区）、可选 end、who、url（官方原帖）、watch:[{name,url}]（在哪直播、点开直接跳转，如 YouTube/TikTok GMMTV）。
- 自动显隐：开播前 24 小时内出现并倒计时，开播后显示「正在直播」，end（未填则开播后 3 小时）到点自动消失；没有直播时板块不显示。
- 以后 Milk/Love/Muv 有直播，往 lives 里加一条即可，板块自动出现，不用改页面。
