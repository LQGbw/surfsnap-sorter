// Supabase Edge Function: wechat-mp
// 作用：接收微信公众号粉丝发送的「登录」或「验证码」消息，调用 Supabase RPC 生成 6 位动态登录码并秒回微信消息！
// 兼容：微信个人订阅号（免认证、免300元开放平台年费）及企业服务号均 100% 支持！
//
// 部署环境变量（在 Supabase Edge Functions Secrets 中设置 WECHAT_MP_TOKEN）：
// - WECHAT_MP_TOKEN: 你在微信公众号后台「基本配置 -> 服务器配置」填写的 Token
// - SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY: Supabase 云函数环境默认自动注入

import { createClient } from "https://esm.sh/@supabase/supabase-js@2";

async function sha1Hex(input: string): Promise<string> {
  const data = new TextEncoder().encode(input);
  const hashBuf = await crypto.subtle.digest("SHA-1", data);
  return Array.from(new Uint8Array(hashBuf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function extractXmlTag(xml: string, tag: string): string {
  const cdataRe = new RegExp(`<${tag}><!\\[CDATA\\[([\\s\\S]*?)\\]\\]><\\/${tag}>`);
  const m1 = xml.match(cdataRe);
  if (m1) return m1[1].trim();
  const plainRe = new RegExp(`<${tag}>([\\s\\S]*?)<\\/${tag}>`);
  const m2 = xml.match(plainRe);
  return m2 ? m2[1].trim() : "";
}

function buildWeChatTextReply(toUser: string, fromUser: string, content: string): string {
  const nowSec = Math.floor(Date.now() / 1000);
  return `<xml>
  <ToUserName><![CDATA[${toUser}]]></ToUserName>
  <FromUserName><![CDATA[${fromUser}]]></FromUserName>
  <CreateTime>${nowSec}</CreateTime>
  <MsgType><![CDATA[text]]></MsgType>
  <Content><![CDATA[${content}]]></Content>
</xml>`;
}

Deno.serve(async (req: Request) => {
  const url = new URL(req.url);
  const signature = url.searchParams.get("signature") || "";
  const timestamp = url.searchParams.get("timestamp") || "";
  const nonce = url.searchParams.get("nonce") || "";
  const echostr = url.searchParams.get("echostr") || "";

  const mpToken = Deno.env.get("WECHAT_MP_TOKEN") || "";
  if (mpToken) {
    const sorted = [mpToken, timestamp, nonce].sort().join("");
    const calcSig = await sha1Hex(sorted);
    if (calcSig !== signature) {
      return new Response("Invalid signature", { status: 403 });
    }
  }

  // 1. 微信公众号后台首次保存「服务器配置」时的 GET 握手验证
  if (req.method === "GET") {
    return new Response(echostr || "ok", {
      status: 200,
      headers: { "Content-Type": "text/plain; charset=utf-8" },
    });
  }

  // 2. 接收粉丝发送的文本消息或关注事件
  const xmlBody = await req.text();
  const fromUserOpenId = extractXmlTag(xmlBody, "FromUserName"); // 摄影师的微信 OpenID
  const mpAccount = extractXmlTag(xmlBody, "ToUserName");
  const msgType = extractXmlTag(xmlBody, "MsgType");
  const content = extractXmlTag(xmlBody, "Content");
  const eventType = extractXmlTag(xmlBody, "Event");

  if (!fromUserOpenId) {
    return new Response("success", { status: 200 });
  }

  const isSubscribe = msgType === "event" && eventType.toLowerCase() === "subscribe";
  const isLoginKeyword =
    msgType === "text" && ["登录", "登陆", "验证码", "激活", "login"].includes(content.trim().toLowerCase());

  if (!isSubscribe && !isLoginKeyword) {
    const helpXml = buildWeChatTextReply(
      fromUserOpenId,
      mpAccount,
      "🏄 欢迎使用冲浪课程智能分片助手！\n发送「登录」即可获取 6 位客户端登录验证码。"
    );
    return new Response(helpXml, {
      status: 200,
      headers: { "Content-Type": "application/xml; charset=utf-8" },
    });
  }

  const supabaseUrl = Deno.env.get("SUPABASE_URL")!;
  const serviceRoleKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;
  const supabase = createClient(supabaseUrl, serviceRoleKey);

  const { data: code, error } = await supabase.rpc("issue_wechat_login_code", {
    p_openid: fromUserOpenId,
  });

  if (error) {
    console.error("issue_wechat_login_code RPC error:", error);
  }

  const replyText = error
    ? "系统繁忙，请稍后再发送「登录」重试。"
    : `🏄 您的冲浪分片助手登录验证码为：\n\n${code}\n\n⏳ 5 分钟内有效，请在电脑客户端输入完成登录。`;

  const replyXml = buildWeChatTextReply(fromUserOpenId, mpAccount, replyText);
  return new Response(replyXml, {
    status: 200,
    headers: { "Content-Type": "application/xml; charset=utf-8" },
  });
});
