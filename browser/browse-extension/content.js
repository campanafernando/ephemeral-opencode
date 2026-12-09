(function(){function e(e){return typeof e==`object`&&!!e&&!Array.isArray(e)}function t(t){if(!e(t))return;let n=t.state,r=t.owner;if(n!==`attached`&&n!==`running`&&n!==`waiting`||r!==`session`&&r!==`user`)return;let i=t.message,a=t.handoffId;if(n!==`waiting`||typeof i==`string`&&typeof a==`string`)return{state:n,owner:r,...typeof t.sessionId==`string`?{sessionId:t.sessionId}:{},...t.readOnly===!0?{readOnly:!0}:{},...typeof i==`string`?{message:i}:{},...typeof a==`string`?{handoffId:a}:{},...t.recording===!0?{recording:!0}:{}}}var n,r,i,a,o,s;globalThis.__opencodeBrowserPageStatus||(globalThis.__opencodeBrowserPageStatus=!0,chrome.runtime.onMessage.addListener((e,i,a)=>{if(typeof e!=`object`||!e||!(`action`in e))return;if(e.action===`evict-extension-frames`){a({removed:k(document)});return}if(e.action===`page-status.clear`)return M();let o=`status`in e?t(e.status):void 0;e.action===`page-status.set`&&o&&(n=o,r=void 0,l())}),chrome.runtime.sendMessage({action:`page-status.ready`}).catch(()=>void 0));function c(){return n?.state===`waiting`&&n.handoffId!==void 0&&!n.recording}function l(){if(!n)return;let e=c();if(!e)j();else if(document.documentElement){let e=a??A(),t=e.getElementById(`pill`);t.dataset.state=`waiting`,e.getElementById(`label`).textContent=`Waiting for you`,t.title=[n.owner===`session`?`An agent opened this tab`:`You let agents use this tab`,n.sessionId?`Session ${n.sessionId}`:void 0].filter(Boolean).join(` · `),e.getElementById(`message`).textContent=n.message??`Finish this step, then continue.`,e.getElementById(`origin`).textContent=v();let i=e.getElementById(`continue`);i.disabled=r===n.handoffId,i.textContent=r===n.handoffId?`Continuing…`:`Continue`,y()}e&&document.documentElement?(s??=new MutationObserver(e=>{n&&c()&&(e.some(e=>e.attributeName===`open`&&e.target!==i&&u(e.target)&&d(e.target))?_():e.some(e=>e.target===i||e.target===o||!i?.isConnected||!o?.isConnected)&&y())}),s.observe(document.documentElement,{childList:!0,subtree:!0,attributeFilter:[`open`]}),i&&s.observe(i,{attributes:!0}),o&&s.observe(o,{attributes:!0})):(s?.disconnect(),s=void 0),p(e)}function u(e){return e instanceof HTMLDialogElement&&e.open}function d(e){if(!(e instanceof Element))return!0;try{if(e.matches(`:modal`))return!0}catch{}let t=e.getBoundingClientRect();return[a?.getElementById(`card`),a?.getElementById(`pill`)].some(e=>{if(!e)return!1;let n=e.getBoundingClientRect();return t.left<n.right&&n.left<t.right&&t.top<n.bottom&&n.top<t.bottom})}var f=!1;function p(e){if(e===f)return;f=e;let t=e?`addEventListener`:`removeEventListener`;document[t](`toggle`,m,!0),document[t](`fullscreenchange`,m,!0)}function m(e){c()&&e.target!==i&&(e.type!==`toggle`||e.newState===`open`&&d(e.target))&&(e.type!==`fullscreenchange`||document.fullscreenElement)&&_()}var h=10,g={second:0,count:0};function _(){if(!i?.isConnected)return y();let e=Math.floor(performance.now()/1e3);if(g.second!==e&&(g={second:e,count:0}),!(++g.count>h)){try{i.matches(`:popover-open`)&&i.hidePopover()}catch{}y()}}function v(){let e=location.origin;return e&&e!==`null`?e:location.protocol===`file:`?location.href:`This page`}function y(){if(i&&document.documentElement){for(let e of i.getAttributeNames())e!==`popover`&&i.removeAttribute(e);if(i.getAttribute(`popover`)!==`manual`&&i.setAttribute(`popover`,`manual`),i.isConnected||document.documentElement.append(i),o){for(let e of o.getAttributeNames())o.removeAttribute(e);o.isConnected||document.documentElement.append(o)}try{i.matches(`:popover-open`)||i.showPopover()}catch{}}}function b(e,t){if(!(`style`in e)||!t.includes(`-`)||e.shadowRoot||e.childNodes.length>0||e.id||e.className||e.getAttribute(`popover`)!==`manual`)return!1;let n=e.style,r=(e,t)=>n.getPropertyValue(e)===t&&n.getPropertyPriority(e)===`important`;return r(`position`,`fixed`)&&r(`display`,`block`)&&r(`z-index`,`2147483647`)&&n.getPropertyValue(`color`)===`initial`&&(n.getPropertyPriority(`all`)===`important`||n.getPropertyPriority(`color`)===`important`)}function x(e){if(e===i||e===o)return null;if(e.shadowRoot)return e.shadowRoot;try{let t=chrome.dom?.openOrClosedShadowRoot?.(e);return S(t)?t:null}catch{return null}}function S(e){return typeof e==`object`&&!!e&&e.nodeType===11&&`host`in e}function C(e){if(e.tagName.toLowerCase()!==`iframe`)return null;try{return e.contentDocument??null}catch{return null}}var w=/^(div|span|style)$/i,T=/^(presentation|none)$/i,E=/^(tabindex|aria-label|aria-labelledby|aria-description|title|contenteditable|draggable)$/i;function D(e){for(let t of e.getAttributeNames()){let n=t.toLowerCase();if(n===`role`){if(!T.test((e.getAttribute(t)??``).trim()))return!1}else if(n.startsWith(`on`)||E.test(n))return!1}return!0}function O(e,t,n){if(e===i||e===o||(e.childNodes?.length??0)>0||!D(e))return!1;let r=e=>{let t=!1;for(let i of Array.from(e.childNodes??[])){if(i.nodeType===8)continue;if(i.nodeType===3){if(i.textContent?.trim())return{ok:!1,hasFrame:!1};continue}if(i.nodeType!==1)return{ok:!1,hasFrame:!1};let e=i;if(n(e)){t=!0;continue}if(!w.test(e.tagName)||x(e))return{ok:!1,hasFrame:!1};if(e.tagName.toLowerCase()===`style`)continue;if(!D(e))return{ok:!1,hasFrame:!1};let a=r(e);if(!a.ok||!a.hasFrame)return{ok:!1,hasFrame:!1};t=!0}return{ok:!0,hasFrame:t}},a=r(t);return a.ok&&a.hasFrame}function k(e){let t=`chrome-extension://${chrome.runtime.id}`,n=e=>{let n=e.tagName.toLowerCase();if(n!==`iframe`&&n!==`frame`&&n!==`object`&&n!==`embed`)return!1;let r=e.getAttribute(`src`)??e.getAttribute(`data`)??``;return r.startsWith(`chrome-extension://`)&&!r.startsWith(t)},r=e=>{let t=e.tagName.toLowerCase();return t.startsWith(`com-1password-`)||e.hasAttribute(`data-onepassword-extension`)||e.hasAttribute(`data-lastpass-root`)||e.id.startsWith(`bitwarden-`)||t===`bit-notification-bar-root`||b(e,t)||e.hasAttribute(`data-dashlanecreated`)&&e.getAttribute(`aria-label`)===`dashlane webcard`},i=(t,n)=>{let r=0,i=(e,a)=>{let o=Array.from(e.querySelectorAll(`*`));for(let s of e.nodeType===1?[e,...o]:o){if(s!==e&&!e.contains(s))continue;if(t(s)){if(n&&a&&S(e)&&O(a,e,t))return a.remove(),r++,!1;s.remove(),r++;continue}let o=x(s);o&&i(o,s);let c=C(s);c&&i(c)}return!0};return(e.nodeType===1||e.nodeType===9||e.nodeType===11)&&i(e),r},a=i(n,!0);return a>0?a:i(r,!1)}function A(){return o=document.createElement(`div`),o.attachShadow({mode:`closed`}).innerHTML=`<style>${F}</style><div id="vignette"></div>`,i=document.createElement(`div`),i.setAttribute(`popover`,`manual`),a=i.attachShadow({mode:`closed`}),a.innerHTML=`<style>${P}</style>
    <div id="card" role="dialog" aria-labelledby="title" aria-describedby="message">
      <div id="head"><span id="dot"></span><span id="title">Your turn</span><span id="source">${N}browse</span></div>
      <p id="origin"></p>
      <p id="message"></p>
      <div id="actions"><button id="continue" type="button">Continue</button></div>
    </div>
    <div id="pill" role="status" aria-live="polite">${N}<span id="label"></span><span id="light"></span></div>`,a.getElementById(`continue`).addEventListener(`click`,e=>{if(!e.isTrusted)return;let t=n?.handoffId;t&&r!==t&&(r=t,l(),chrome.runtime.sendMessage({action:`handoff.complete`,handoffId:t}).catch(()=>{r=void 0,l()}))}),i.addEventListener(`toggle`,()=>{c()&&queueMicrotask(y)}),a}function j(){i?.remove(),o?.remove(),o=void 0,i=void 0,a=void 0}function M(){n=void 0,r=void 0,s?.disconnect(),s=void 0,p(!1),j()}var N=`<svg class="mark" viewBox="0 0 16 20" width="9" height="11" aria-hidden="true"><path d="M12 16H4V8h8v8Z" fill="currentColor" opacity=".45"/><path d="M12 4H4v12h8V4Zm4 16H0V0h16v20Z" fill="currentColor"/></svg>`,P=`
  :host { all: initial !important; display: flex !important; flex-direction: column !important;
    align-items: flex-end !important; gap: 10px !important; position: fixed !important; inset: 12px 12px auto auto !important;
    width: max-content !important; height: auto !important; max-width: 100vw !important; margin: 0 !important;
    padding: 0 !important; border: 0 !important; box-sizing: border-box !important;
    background: transparent !important; overflow: visible !important; z-index: 2147483647 !important;
    pointer-events: none !important; }
  * { box-sizing: border-box; }
  #pill, #card { --bg: #161616; --fg: #ededed; --muted: #a0a0a0; --faint: #707070; --ring: rgba(255,255,255,.09);
    --running: #f5a524; --waiting: #4c8dff; --idle: #7a7a7a; --button: #ededed; --button-fg: #111; --button-hover: #fff;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; font-style: normal;
    font-synthesis: none; text-transform: none; text-align: left; -webkit-font-smoothing: antialiased; color: var(--fg); }
  #pill { position: relative; display: inline-flex; align-items: center; gap: 7px; height: 26px;
    padding: 0 10px 0 9px; border-radius: 999px; background: color-mix(in srgb, var(--bg) 92%, transparent);
    box-shadow: 0 0 0 1px var(--ring), 0 6px 16px rgba(0,0,0,.22); backdrop-filter: blur(10px);
    font-size: 12px; font-weight: 500; line-height: 26px; letter-spacing: -.01em; white-space: nowrap; }
  .mark { flex: none; display: block; }
  #pill .mark { color: var(--fg); }
  #label { display: block; }
  #light { flex: none; width: 6px; height: 6px; border-radius: 999px; background: var(--idle); }
  #pill[data-state="waiting"] #light { background: var(--waiting); box-shadow: 0 0 0 3px color-mix(in srgb, var(--waiting) 24%, transparent); }
  #card { position: relative; width: min(640px, calc(100vw - 16px)); max-height: calc(100vh - 16px); overflow: auto;
    padding: 20px 20px 20px 22px; border-radius: 16px; background: var(--bg); pointer-events: auto; user-select: text;
    box-shadow: 0 0 0 1px var(--ring), 0 18px 44px rgba(0,0,0,.34); animation: enter .22s cubic-bezier(.2,.8,.2,1) both; }
  #head { display: flex; align-items: center; gap: 8px; height: 28px; }
  #dot { flex: none; width: 12px; height: 12px; border-radius: 999px; background: var(--waiting);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--waiting) 24%, transparent); }
  #title { font-size: 24px; font-weight: 600; line-height: 30px; letter-spacing: -.01em; }
  #source { margin-left: auto; display: inline-flex; align-items: center; gap: 5px; color: var(--faint); font-size: 18px;
    font-weight: 500; line-height: 28px; }
  #source .mark { width: 10px; height: 13px; }
  #origin { margin: 10px 0 0; color: var(--fg); font-size: 20px; font-weight: 500; line-height: 27px; overflow-wrap: anywhere; }
  #message { margin: 10px 0 18px; color: var(--muted); font-size: 20px; line-height: 28px; overflow-wrap: anywhere; }
  #actions { display: flex; justify-content: flex-end; }
  #continue { all: unset; box-sizing: border-box; cursor: pointer; height: 52px; padding: 0 28px; border-radius: 10px;
    background: var(--button); color: var(--button-fg); font-family: inherit; font-size: 22px; font-weight: 600; line-height: 52px;
    transition: background-color .12s; }
  #continue:hover { background: var(--button-hover); }
  #continue:focus-visible { outline: 2px solid var(--waiting); outline-offset: 2px; }
  #continue:disabled { cursor: default; opacity: .6; }
  @media (prefers-color-scheme: light) {
    #pill, #card { --bg: #ffffff; --fg: #171717; --muted: #5f5f5f; --faint: #8f8f8f; --ring: rgba(0,0,0,.09);
      --running: #d97706; --waiting: #2563eb; --idle: #a3a3a3; --button: #171717; --button-fg: #fff; --button-hover: #000; }
    #pill { box-shadow: 0 0 0 1px var(--ring), 0 6px 16px rgba(0,0,0,.10); }
    #card { box-shadow: 0 0 0 1px var(--ring), 0 18px 44px rgba(0,0,0,.14); }
  }
  @keyframes enter { from { opacity: 0; transform: translateY(6px) scale(.98); } }
  @media (prefers-reduced-motion: reduce) { #light, #card { animation: none !important; } }
`,F=`
  :host { all: initial !important; display: block !important; position: fixed !important; inset: 0 !important;
    margin: 0 !important; padding: 0 !important; border: 0 !important; background: transparent !important;
    z-index: 2147483647 !important; pointer-events: none !important; }
  #vignette { position: absolute; inset: 0; pointer-events: none; box-shadow: inset 0 0 0 2px rgba(76,141,255,.55), inset 0 0 80px rgba(76,141,255,.10);
    animation: fade .3s ease-out both; }
  @keyframes fade { from { opacity: 0; } }
  @media (prefers-reduced-motion: reduce) { #vignette { animation: none !important; } }
`})();