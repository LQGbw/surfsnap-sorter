# 💎 微信公众号验证码登录 + Supabase 兑换码系统上线指南

本系统已内置 **「本地沙盒仿真 + Supabase 云端生产」双模引擎**：
- **本地零配置即刻体验**：在未填写 Supabase 密钥前，软件默认运行在 **本地沙盒模式**，你可以直接在界面点击“模拟公众号拿验证码”以及打开 `http://127.0.0.1:18765/admin` 批量生成卡密，完整体验商业闭环。
- **正式发给客户收费前**，按下面 3 步切到云端生产环境（全程免买云服务器、个人微信订阅号即可 0 成本开通）：

---

## 第一步：初始化 Supabase（或国内 MemFire Cloud）数据库

1. 注册并创建一个免费项目（海外/通用推荐 [Supabase](https://supabase.com)，国内直连免代理也可考虑兼容 Supabase 协议的托管服务）。
2. 进入控制台左侧 **SQL Editor** -> 点击 **New query**。
3. 打开本项目下的 [`supabase/schema.sql`](./schema.sql)，**全选复制粘贴进去，点击 `Run`**。
   - 自动创建用户表、设备限绑表（默认 1 号限绑 2 台电脑）、动态登录码表、兑换码表与防爆破限流表；
   - 自动开启严格的 **RLS 行级锁**（即使别人反编译 `.exe` 拿到 `Anon Key`，也无法查询任何一张未售出的兑换码！）。
4. 在控制台 **Project Settings -> API** 中记下：
   - `Project URL`（填到软件客户端）
   - `anon public` Key（填到软件客户端，安全公开）
   - `service_role secret` Key（**仅你自己保存在 `/admin` 发卡台用于批量产卡，绝不打包发给客户！**）

---

## 第二步：部署微信公众号自动回复 6 位验证码接口

1. 安装 Supabase CLI 后，在项目根目录部署 [`supabase/functions/wechat-mp/index.ts`](./functions/wechat-mp/index.ts)：
   ```powershell
   supabase secrets set WECHAT_MP_TOKEN=你自定义的任意英文Token字符串
   supabase functions deploy wechat-mp --no-verify-jwt
   ```
   部署后会得到一个免运维 HTTPS 地址：`https://<你的项目ID>.supabase.co/functions/v1/wechat-mp`
2. 登录 [微信公众平台](https://mp.weixin.qq.com)（**个人身份证注册的免费订阅号即可！**）：
   - 先在 **设置与开发 -> 公众号设置** 下载你的公众号二维码图片（放到图床或软件 `static/` 目录供客户端弹窗展示）；
   - 进入 **设置与开发 -> 基本配置 -> 服务器配置（点击修改配置并启用）**：
     - **URL**：填上面得到的 `https://<你的项目ID>.supabase.co/functions/v1/wechat-mp`
     - **Token**：填上面设置的 `WECHAT_MP_TOKEN`
     - **消息加解密方式**：选 **明文模式**（HTTPS 已全程 TLS 加密）
   - 点击提交！现在任何摄影师用微信扫你的公众号二维码并发送 **「登录」**，1 秒内就会收到 6 位动态登录码！

---

## 第三步：在 `/admin` 发卡后台填入配置并打包 `.exe`

1. 启动本程序，浏览器访问作者专属发卡后台：`http://127.0.0.1:18765/admin`
2. 在 **「云端连接与公众号展示配置」** 填入你的 `Supabase URL`、`Anon Key`、公众号名称与二维码图片地址，勾选 **「同步写入打包配置 (`public_auth_config.json`)」** 并保存。
3. 在同一页面批量生成 `月卡 (30天)` / `季卡 (90天)` / `年卡 (365天)` 兑换码，一键复制贴入淘宝/闲鱼/面包多自动发货商品库。
4. 双击根目录 `打包EXE.bat` 打包分发给其他摄影师即可收钱变现！

---

## 第四步（海外版 / 免微信邮箱验证码登录补充说明）

客户端已原生集成 **「✉️ 邮箱验证码登录（海外 / 通用）」** Tab，与微信公众号共用同一张用户表和同一套 `SURF-XXXX-XXXX-XXXX` 兑换码：

1. **在 Supabase `SQL Editor` 补充运行 `bind_email_auth_user` 函数**（已包含在最新版 [`supabase/schema.sql`](./schema.sql) 中）。
2. **让邮件直接显示 6 位数字验证码（推荐）**：
   - 进入 Supabase 左侧 **`Authentication` ➔ `Email Templates` ➔ 选择 `Magic Link`（以及 `Confirm signup`）**；
   - 在邮件正文模板中加入 `{{ .Token }}`（例如：`Your SurfSnap login verification code is: <b>{{ .Token }}</b>`）并保存；
   - *注：即便你还没改邮件模板，用户收到默认的确认链接邮件时，把链接直接粘贴到软件验证码框里也已做好自动解析兼容！*

