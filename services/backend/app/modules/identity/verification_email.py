"""企小帮身份邮件。纯文本与 HTML 同源，字标不依赖远程图片，邮件被拦图时仍可读。"""

import re
from email.message import EmailMessage
from email.utils import formataddr

# 仅渲染枚举和服务端生成的数字；不把收件人、设备名或外部传参直接拼入 HTML。
ACTIONS = {
    "register": ("注册企小帮账号", "您正在注册企小帮账号。请在注册页面输入下方验证码，完成邮箱验证。"),
    "login": ("登录企小帮", "您正在使用邮箱登录企小帮。请在登录页面输入下方验证码。"),
    "reset": ("重置登录密码", "您正在重置企小帮账号的密码。请在找回密码页面输入下方验证码。"),
    "bind": ("绑定邮箱", "您正在为企小帮账号绑定此邮箱。请在账号安全页面输入下方验证码。"),
}


def verification_email(sender: str, target: str, purpose: str, code: str) -> EmailMessage:
    """构造 multipart/alternative。主题与收件箱预览不含验证码；正文数字连续，便于长按复制。"""
    if not re.fullmatch("[0-9]{6}", code):
        raise ValueError("验证码必须为六位数字")
    title, body = ACTIONS[purpose]
    msg = EmailMessage()
    msg["Subject"] = "企小帮 · " + title + "验证码"
    msg["From"] = formataddr(("企小帮", sender))
    msg["To"] = target
    note = "请勿向任何人提供验证码，企小帮工作人员也不会向您索取。"
    warning = "如果这不是您的操作，请忽略此邮件。"
    footer = "© 2026 企小帮"
    msg.set_content(
        f"企小帮 · 账号安全\n{title}\n\n{body}\n\n验证码：{code}（5 分钟内有效）\n\n{note}\n{warning}\n此邮件由系统自动发送，请勿直接回复。\n{footer}"
    )
    msg.add_alternative(
        f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>企小帮 · {title}</title></head>
<body style="margin:0;background:#f6f5f1;color:#24272d;font-family:'PingFang SC','Microsoft YaHei',Arial,sans-serif">
<div style="display:none;max-height:0;overflow:hidden">企小帮账号安全提醒 · 验证码 5 分钟内有效，请勿转发。</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td align="center" style="padding:32px 12px">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;background:#fff;border-radius:18px;border:1px solid #e7e3dc">
<tr><td style="padding:23px 6%;border-radius:17px 17px 0 0;background:#23272e;color:#fff">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr>
<td width="40" align="center" style="font:bold 24px/40px 'Songti SC',SimSun,serif;color:#24272d;border-radius:12px 4px 12px 4px;background:#e5c995">企</td>
<td style="padding-left:12px;font:bold 22px 'Songti SC',SimSun,serif;letter-spacing:2px">企小帮</td>
<td align="right" style="color:#e5c995;font-size:13px;letter-spacing:2px">账号安全</td></tr></table>
</td></tr>
<tr><td style="padding:32px 6% 26px">
<h1 style="margin:0 0 16px;font-size:24px;line-height:1.45">{title}</h1>
<p style="font-size:15px;color:#52565c;line-height:1.9;margin:0">{body}</p>
<div style="text-align:center;margin:24px 0;background:#faf7f0;border:1px solid #eaddc4;border-radius:12px;padding:22px 0">
<div style="font:bold 36px/48px 'Courier New',monospace;letter-spacing:6px;padding-left:6px;color:#24272d">{code}</div>
<div style="font-size:14px;line-height:22px;color:#805e2c;margin-top:6px">验证码 <b>5 分钟</b> 内有效</div></div>
<p style="font-size:14px;line-height:1.85;margin:0;color:#52565c">{note}<br>{warning}</p>
</td></tr>
<tr><td style="padding:18px 6%;border-top:1px solid #ede9e2;font-size:12px;line-height:1.9;color:#6a6e73">
此邮件由系统自动发送，请勿直接回复。<br>{footer}</td></tr></table>
</td></tr></table></body></html>""",
        subtype="html",
    )
    return msg
