# -*- coding: utf-8 -*-
"""每日免费积分领取助手（RunningHub 国际站 / Vidu）。

原则：
- 只在按钮文案明确含「领取 / 签到 / daily claim / check-in」时才点。
- 不点「去完成」「充值」「开通会员」这类会改变创作流程的按钮。
- 找不到入口时不报错、不阻塞生成，只如实 log；很多站点每日登录积分是自动到账的。
"""
import json
import re
import time

CLAIM_RE = re.compile(r"领取|签到|每日免费|daily\s*claim|check[- ]?in", re.I)


def _js(tab, expr):
    return tab.eval(expr)


def _claim_buttons(tab):
    raw = _js(tab, """JSON.stringify([...document.querySelectorAll('button,a')]
      .filter(e=>e.offsetParent!==null)
      .map((e,i)=>({i,tag:e.tagName,txt:(e.innerText||'').trim().slice(0,80),
                    aria:e.getAttribute('aria-label')||''}))
      .filter(x=>/%s/i.test(x.txt+' '+x.aria)))""" % CLAIM_RE.pattern)
    try:
        return json.loads(raw or "[]")
    except Exception:  # noqa: BLE001
        return []


def _click_claims(tab, site, log):
    items = _claim_buttons(tab)
    if not items:
        log("  %s：没有可点击的每日领取/签到按钮（可能已自动到账）" % site)
        return 0
    n = 0
    for it in items[:8]:
        ok = _js(tab, """(()=>{const es=[...document.querySelectorAll('button,a')]
          .filter(e=>e.offsetParent!==null);const e=es[%d];
          if(!e)return false;e.click();return true})()""" % it["i"])
        if ok:
            n += 1
            log("  %s：已点「%s」" % (site, it["txt"].replace("\n", " ")))
            time.sleep(1.8)
    return n


def _esc(tab):
    for typ in ("keyDown", "keyUp"):
        try:
            tab.send("Input.dispatchKeyEvent", type=typ, key="Escape", code="Escape",
                     windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
        except Exception:  # noqa: BLE001
            pass
    time.sleep(0.4)


def claim_rhai(tab, log=print):
    """RunningHub 国际站：展开账户菜单，点任何明确的每日领取按钮。"""
    try:
        opened = _js(tab, r"""(()=>{
          const mail=[...document.querySelectorAll('*')].find(e=>e.offsetParent!==null
            &&/^[\w.+-]+@[\w.-]+\.[a-z]{2,}$/i.test((e.innerText||'').trim()));
          if(mail){mail.click();return 'MAIL'}
          const btn=document.querySelector('[class*=sidebar-user]');
          if(btn){btn.click();return 'AVATAR'}
          return 'NO'
        })()""")
        time.sleep(1.2)
        n = _click_claims(tab, "Runow(ai)", log)
        log("  Runow(ai)：每日积分检查完成（入口=%s，点击=%d）" % (opened, n))
        _esc(tab)
        return n
    except Exception as e:  # noqa: BLE001
        log("  Runow(ai)：每日积分检查跳过（%s）" % e)
        return 0


def claim_vidu(tab, log=print):
    """Vidu：点顶部礼物图标，点任何明确的每日领取按钮。"""
    try:
        opened = _js(tab, r"""(()=>{const b=[...document.querySelectorAll('button')]
          .find(e=>e.offsetParent!==null&&e.querySelector('img[src*=gift-icon]'));
          if(!b)return 'NO';b.click();return 'OK'})()""")
        time.sleep(1.2)
        n = _click_claims(tab, "Vidu", log)
        if not n:
            # 礼物面板里的「去完成」是任务积分，不是每日签到，不自动点。
            task = _js(tab, "(()=>document.body.innerText.includes('免费获得积分')?'TASKS_ONLY':'NO_PANEL')()")
            if task == "TASKS_ONLY":
                log("  Vidu：只有任务积分（图生视频/主体参考），无每日签到按钮")
        log("  Vidu：每日积分检查完成（入口=%s，点击=%d）" % (opened, n))
        _esc(tab)
        return n
    except Exception as e:  # noqa: BLE001
        log("  Vidu：每日积分检查跳过（%s）" % e)
        return 0
