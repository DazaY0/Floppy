import{a as b}from"./chunk-EJH3X7MF.js";import"./chunk-QSADOQ4B.js";import"./chunk-KAIQZTXA.js";import{a as x}from"./chunk-GQ2HFIZ2.js";import"./chunk-Q2SIQ3V3.js";import"./chunk-I27K5SLC.js";import"./chunk-WB57YBC4.js";import{a as s}from"./chunk-HY7UY4QQ.js";import"./chunk-SBCQIPTM.js";import"./chunk-5R22TPBF.js";import"./chunk-5LPA75MK.js";import"./chunk-NXEU6WMA.js";import"./chunk-4STVDD4R.js";import"./chunk-3RYPVPN5.js";import"./chunk-X6WBBBWP.js";import"./chunk-NW76BUFZ.js";import"./chunk-PNA47M32.js";import{a as h}from"./chunk-S6EGVGZJ.js";import"./chunk-OKOIGU46.js";import"./chunk-UJSOPHQ6.js";import"./chunk-6KTUWRKT.js";import"./chunk-UJKJQW6P.js";import"./chunk-HZMAQ2QS.js";import{c as u}from"./chunk-LZFSI3KX.js";import{d as g}from"./chunk-ENJOBGBJ.js";import"./chunk-33LSYZNJ.js";import{a as p,c as l}from"./chunk-TFHLQ7R6.js";import{b as i}from"./chunk-SQE76S5B.js";var M=i(p());var f=i(p());var n=i(l()),m=document.createElement("canvas");m.width=m.height=1;var d=m.getContext("2d");function k(t,e){if(!t)return e;if(/^(?:#|rgba?\()/i.test(t.trim()))return t.trim();if(!d)return e;d.clearRect(0,0,1,1),d.fillStyle=e,d.fillStyle=t,d.fillRect(0,0,1,1);let[a,r,o,c]=d.getImageData(0,0,1,1).data;return`rgba(${a}, ${r}, ${o}, ${c/255})`}function w(){let t=h(),e=(r,o)=>t.getPropertyValue(r).trim()||o,a=(r,o)=>k(e(r,o),o);return{card:a("--color-surface","#27272a"),text:a("--color-text","#fafafa"),textSecondary:a("--color-text-secondary","#d4d4d8"),textMuted:a("--color-text-muted","#a1a1aa"),border:a("--color-surface-border","#3f3f46"),link:a("--color-link","#818cf8"),star:a("--color-warning","#facc15"),chipBackground:"rgba(24, 24, 27, 0.92)",chipText:"#ffffff",placeholder:a("--color-surface-strong","#3f3f46"),progressTrack:"rgba(24, 24, 27, 0.6)",progressFill:a("--color-accent","#6366f1"),progressPaused:"rgba(99, 102, 241, 0.4)",rating:{lit:a("--color-warning","#facc15"),unlit:a("--color-surface-muted","#52525b"),muted:a("--color-text-muted","#a1a1aa"),focusStyle:{}}}}var R=`
  [data-detail-related-root] [data-detail-related-active="true"] {
    border-radius: 10px;
    outline: 2px solid #4338ca;
    outline-offset: 0;
  }
  [data-detail-related-root] .media-card-year {
    max-height: 0;
    margin-top: 0;
    overflow: hidden;
    opacity: 0;
    color: rgba(255, 255, 255, 0.82);
    font-weight: 400;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.9);
    transition: max-height 0.2s ease, margin-top 0.2s ease, opacity 0.2s ease;
  }
  [data-detail-related-root] .media-card:hover .media-card-year {
    max-height: 2lh;
    margin-top: 0.25rem;
    opacity: 1;
  }
  [data-detail-related-root] .media-card .media-card-visual {
    aspect-ratio: 2 / 3;
  }
  [data-detail-related-root] .media-card .media-card-poster {
    height: auto !important;
    aspect-ratio: auto !important;
  }
  [data-detail-related-root] .media-card .media-card-body {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 10;
  }
  [data-detail-related-root] .media-card-title {
    display: block;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
    -webkit-line-clamp: unset;
    line-clamp: unset;
  }
  #detail-secondary-content [data-detail-section="recommendations"] ul {
    margin-top: 0;
    margin-bottom: 0;
  }
  #detail-secondary-content [data-detail-section="recommendations"] h3 {
    line-height: 28px;
  }
`;function S(t,e){if(e){if(e.kind==="link"){e.href&&s(e.href);return}if(e.kind==="post"){window.htmx?.ajax("POST",e.url,{target:e.target,swap:e.swap,values:e.vals,headers:{"X-CSRFToken":t?.csrfToken||t?.actions?.csrfToken||""}});return}x(e)}}function T(t,e){let a=t?.rating?.rateUrl;a&&window.htmx?.ajax("POST",a,{swap:"none",headers:{"X-CSRFToken":t.csrfToken||""},values:{score:e??t.rating.value,toggle:!0}})}function E({props:t}){let[e,a]=(0,f.useState)(w);return(0,f.useEffect)(()=>{let r=()=>a(w());r();let o=new MutationObserver(r);o.observe(document.documentElement,{attributes:!0,attributeFilter:["class","style"]});let c=window.matchMedia("(prefers-color-scheme: dark)");return c.addEventListener("change",r),()=>{o.disconnect(),c.removeEventListener("change",r)}},[]),(0,n.jsxs)(n.Fragment,{children:[(0,n.jsx)("style",{children:R}),(0,n.jsx)(b,{model:t.model,labels:t.labels,palette:e,web:!0,onOpen:r=>{r?.href&&s(r.href)},onOpenLink:r=>{r&&s(r)},onOpenExternal:r=>{r&&window.open(r,"_blank","noopener,noreferrer")},onAction:S,onRate:T,renderActionIcon:r=>(0,n.jsx)(u,{spec:r.icon})})]})}function y({host:t,props:e}){return(0,n.jsx)(E,{host:t,props:e})}var v=i(l());function _(t,e){return g(t,(0,v.jsx)(y,{host:t,props:e}))}export{_ as mountDetailRelated};
