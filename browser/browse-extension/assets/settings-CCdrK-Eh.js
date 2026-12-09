import{$ as e,$t as t,A as n,At as r,B as i,Bt as a,Ct as o,D as s,Dt as c,E as l,Et as u,F as d,Ft as f,G as p,Gt as m,H as h,Ht as g,I as _,It as v,J as y,Jt as ee,Kt as b,L as x,Lt as S,M as C,Mt as w,N as te,Nt as ne,O as T,Ot as E,P as re,Pt as D,Q as ie,Qt as O,R as ae,Rt as k,St as A,T as j,Tt as M,U as N,Ut as P,V as oe,Vt as F,W as se,Wt as I,Xt as L,Y as ce,Yt as R,Zt as le,_t as ue,a as z,b as de,c as fe,d as pe,dt as me,en as B,f as he,i as ge,in as V,it as H,j as _e,jt as ve,k as ye,kt as be,l as U,mt as W,n as xe,nn as G,o as Se,ot as Ce,pt as we,q as Te,qt as K,r as Ee,rn as De,rt as q,st as Oe,t as ke,tn as Ae,tt as je,u as Me,ut as Ne,v as Pe,vt as Fe,w as Ie,wt as Le,xt as J,y as Re,yt as ze,z as Be,zt as Ve}from"./relay-form-CCrpWenR.js";import{C as He,D as Ue,S as We,V as Ge,a as Ke,b as qe,c as Je,d as Ye,g as Xe,h as Ze,i as Qe,l as $e,m as et,n as tt,o as nt,r as rt,s as it,t as at,u as ot,w as st,x as ct,y as lt}from"./protocol-BDn6Mi2l.js";var ut=Symbol(`fallback`);function dt(e){for(let t of e)t.dispose()}function ft(e,t,n,r={}){let i=new Map;return B(()=>dt(i.values())),()=>{let n=e()||[];return n[f],De(()=>{if(!n.length)return dt(i.values()),i.clear(),r.fallback?[ee(e=>(i.set(ut,{dispose:e}),r.fallback()))]:[];let e=Array(n.length),o=i.get(ut);if(!i.size||o){o?.dispose(),i.delete(ut);for(let r=0;r<n.length;r++){let i=n[r],o=t(i,r);a(e,i,r,o)}return e}let s=new Set(i.keys());for(let r=0;r<n.length;r++){let o=n[r],c=t(o,r);s.delete(c);let l=i.get(c);l?(e[r]=l.mapped,l.setIndex?.(r),l.setItem(()=>o)):a(e,o,r,c)}for(let e of s)i.get(e)?.dispose(),i.delete(e);return e})};function a(e,t,r,a){ee(o=>{let[s,c]=R(t),l={setItem:c,dispose:o};if(n.length>1){let[e,t]=R(r);l.setIndex=t,l.mapped=n(s,e)}else l.mapped=n(s);i.set(a,l),e[r]=l.mapped})}}function pt(e){let{by:t}=e;return b(ft(()=>e.each,typeof t==`function`?t:e=>e[t],e.children,`fallback`in e?{fallback:()=>e.fallback}:void 0))}var mt=[`id`,`name`,`validationState`,`required`,`disabled`,`readOnly`];function ht(e){let t=`form-control-${L()}`,n=W({id:t},e),[r,i]=R(),[a,o]=R(),[s,c]=R(),[l,u]=R();return{formControlContext:{name:()=>J(n.name)??J(n.id),dataset:b(()=>({"data-valid":J(n.validationState)===`valid`?``:void 0,"data-invalid":J(n.validationState)===`invalid`?``:void 0,"data-required":J(n.required)?``:void 0,"data-disabled":J(n.disabled)?``:void 0,"data-readonly":J(n.readOnly)?``:void 0})),validationState:()=>J(n.validationState),isRequired:()=>J(n.required),isDisabled:()=>J(n.disabled),isReadOnly:()=>J(n.readOnly),labelId:r,fieldId:a,descriptionId:s,errorMessageId:l,getAriaLabelledBy:(e,t,n)=>{let i=n!=null||r()!=null;return[n,r(),i&&t!=null?e:void 0].filter(Boolean).join(` `)||void 0},getAriaDescribedBy:e=>[s(),l(),e].filter(Boolean).join(` `)||void 0,generateId:Ce(()=>J(n.id)),registerLabel:j(i),registerField:j(o),registerDescription:j(c),registerErrorMessage:j(u)}}}var gt=I();function _t(){let e=V(gt);if(e===void 0)throw Error("[kobalte]: `useFormControlContext` must be used within a `FormControlContext.Provider` component");return e}function vt(e){let t=_t(),n=W({id:t.generateId(`description`)},e);return m(()=>B(t.registerDescription(n.id))),g(N,O({as:`div`},()=>t.dataset(),n))}var yt=w(`<option>`),bt=w(`<div aria-hidden=true><input type=text style=font-size:16px><select tabindex=-1><option>`);function xt(e){let n,[i,a]=G(e,[`ref`,`onChange`,`collection`,`selectionManager`,`isOpen`,`isMultiple`,`isVirtualized`,`focusTrigger`]),o=_t(),[s,c]=R(!1),l=e=>{let t=i.collection.getItem(e);return g(k,{get when(){return t?.type===`item`},get children(){var n=yt();return n.value=e,M(n,()=>t?.textValue),K(()=>n.selected=i.selectionManager.isSelected(e)),n}})};return m(t(()=>i.selectionManager.selectedKeys(),(e,t)=>{t&&ce(e,t)||(c(!0),n?.dispatchEvent(new Event(`input`,{bubbles:!0,cancelable:!0})),n?.dispatchEvent(new Event(`change`,{bubbles:!0,cancelable:!0})))},{defer:!0})),(()=>{var e=bt(),t=e.firstChild,u=t.nextSibling;u.firstChild,t.addEventListener(`focus`,()=>i.focusTrigger()),u.addEventListener(`change`,e=>{q(e,i.onChange),s()||i.selectionManager.setSelectedKeys(new Set([e.target.value])),c(!1)});var d=Fe(e=>n=e,i.ref);return typeof d==`function`&&ne(d,u),r(u,O({get multiple(){return i.isMultiple},get name(){return o.name()},get required(){return o.isRequired()},get disabled(){return o.isDisabled()},get size(){return i.collection.getSize()},get value(){return i.selectionManager.firstSelectedKey()??``}},a),!1,!0),M(u,g(k,{get when(){return i.isVirtualized},get fallback(){return g(v,{get each(){return[...i.collection.getKeys()]},children:l})},get children(){return g(v,{get each(){return[...i.selectionManager.selectedKeys()]},children:l})}}),null),K(n=>{var r=ue,a=i.selectionManager.isFocused()||i.isOpen?-1:0,s=o.isRequired(),c=o.isDisabled(),l=o.isReadOnly();return n.e=ve(e,r,n.e),a!==n.t&&E(t,`tabindex`,n.t=a),s!==n.a&&(t.required=n.a=s),c!==n.o&&(t.disabled=n.o=c),l!==n.i&&(t.readOnly=n.i=l),n},{e:void 0,t:void 0,a:void 0,o:void 0,i:void 0}),e})()}var St=new WeakMap;function Ct(e){let t=St.get(e);if(t!=null)return t;t=0;for(let n of e)n.type===`item`&&t++;return St.set(e,t),t}h({},{Item:()=>Ot,ItemDescription:()=>kt,ItemIndicator:()=>At,ItemLabel:()=>jt,Listbox:()=>Pt,Root:()=>Mt,Section:()=>Nt,useListboxContext:()=>Tt});var wt=I();function Tt(){let e=V(wt);if(e===void 0)throw Error("[kobalte]: `useListboxContext` must be used within a `Listbox` component");return e}var Et=I();function Dt(){let e=V(Et);if(e===void 0)throw Error("[kobalte]: `useListboxItemContext` must be used within a `Listbox.Item` component");return e}function Ot(e){let t,n=Tt(),r=`${n.generateId(`item`)}-${L()}`,i=W({id:r},e),[a,o]=G(i,[`ref`,`item`,`aria-label`,`aria-labelledby`,`aria-describedby`,`onPointerMove`,`onPointerDown`,`onPointerUp`,`onClick`,`onKeyDown`,`onMouseDown`,`onFocus`]),[s,c]=R(),[l,u]=R(),d=()=>n.listState().selectionManager(),f=()=>d().focusedKey()===a.item.key,p=Te({key:()=>a.item.key,selectionManager:d,shouldSelectOnPressUp:n.shouldSelectOnPressUp,allowsDifferentPressOrigin:()=>n.shouldSelectOnPressUp()&&n.shouldFocusOnHover(),shouldUseVirtualFocus:n.shouldUseVirtualFocus,disabled:()=>a.item.disabled},()=>t),m=()=>{if(d().selectionMode()!==`none`)return p.isSelected()},h=b(()=>!(me()&&we())),_=()=>h()?a[`aria-label`]:void 0,v=()=>h()?s():void 0,y=()=>h()?l():void 0,ee=()=>{if(!n.isVirtualized())return;let e=n.listState().collection().getItem(a.item.key)?.index;return e==null?void 0:e+1},x=()=>{if(n.isVirtualized())return Ct(n.listState().collection())},S=e=>{q(e,a.onPointerMove),e.pointerType===`mouse`&&!p.isDisabled()&&n.shouldFocusOnHover()&&(Oe(e.currentTarget),d().setFocused(!0),d().setFocusedKey(a.item.key))},C=b(()=>({"data-disabled":p.isDisabled()?``:void 0,"data-selected":p.isSelected()?``:void 0,"data-highlighted":f()?``:void 0})),w={isSelected:p.isSelected,dataset:C,generateId:Ce(()=>o.id),registerLabelId:j(c),registerDescriptionId:j(u)};return g(Et.Provider,{value:w,get children(){return g(N,O({as:`li`,ref(e){var n=Fe(e=>t=e,a.ref);typeof n==`function`&&n(e)},role:`option`,get tabIndex(){return p.tabIndex()},get"aria-disabled"(){return p.isDisabled()},get"aria-selected"(){return m()},get"aria-label"(){return _()},get"aria-labelledby"(){return v()},get"aria-describedby"(){return y()},get"aria-posinset"(){return ee()},get"aria-setsize"(){return x()},get"data-key"(){return p.dataKey()},get onPointerDown(){return H([a.onPointerDown,p.onPointerDown])},get onPointerUp(){return H([a.onPointerUp,p.onPointerUp])},get onClick(){return H([a.onClick,p.onClick])},get onKeyDown(){return H([a.onKeyDown,p.onKeyDown])},get onMouseDown(){return H([a.onMouseDown,p.onMouseDown])},get onFocus(){return H([a.onFocus,p.onFocus])},onPointerMove:S},C,o))}})}function kt(e){let t=Dt(),n=W({id:t.generateId(`description`)},e);return m(()=>B(t.registerDescriptionId(n.id))),g(N,O({as:`div`},()=>t.dataset(),n))}function At(e){let t=Dt(),n=W({id:t.generateId(`indicator`)},e),[r,i]=G(n,[`forceMount`]);return g(k,{get when(){return r.forceMount||t.isSelected()},get children(){return g(N,O({as:`div`,"aria-hidden":`true`},()=>t.dataset(),i))}})}function jt(e){let t=Dt(),n=W({id:t.generateId(`label`)},e);return m(()=>B(t.registerLabelId(n.id))),g(N,O({as:`div`},()=>t.dataset(),n))}function Mt(e){let t,n=`listbox-${L()}`,r=W({id:n,selectionMode:`single`,virtualized:!1},e),[i,a]=G(r,`ref.children.renderItem.renderSection.value.defaultValue.onChange.options.optionValue.optionTextValue.optionDisabled.optionGroupChildren.state.keyboardDelegate.autoFocus.selectionMode.shouldFocusWrap.shouldUseVirtualFocus.shouldSelectOnPressUp.shouldFocusOnHover.allowDuplicateSelectionEvents.disallowEmptySelection.selectionBehavior.selectOnFocus.disallowTypeAhead.allowsTabNavigation.virtualized.scrollToItem.scrollRef.onKeyDown.onMouseDown.onFocusIn.onFocusOut`.split(`.`)),o=b(()=>i.state?i.state:p({selectedKeys:()=>i.value,defaultSelectedKeys:()=>i.defaultValue,onSelectionChange:i.onChange,allowDuplicateSelectionEvents:()=>J(i.allowDuplicateSelectionEvents),disallowEmptySelection:()=>J(i.disallowEmptySelection),selectionBehavior:()=>J(i.selectionBehavior),selectionMode:()=>J(i.selectionMode),dataSource:()=>i.options??[],getKey:()=>i.optionValue,getTextValue:()=>i.optionTextValue,getDisabled:()=>i.optionDisabled,getSectionChildren:()=>i.optionGroupChildren})),s=te({selectionManager:()=>o().selectionManager(),collection:()=>o().collection(),autoFocus:()=>J(i.autoFocus),shouldFocusWrap:()=>J(i.shouldFocusWrap),keyboardDelegate:()=>i.keyboardDelegate,disallowEmptySelection:()=>J(i.disallowEmptySelection),selectOnFocus:()=>J(i.selectOnFocus),disallowTypeAhead:()=>J(i.disallowTypeAhead),shouldUseVirtualFocus:()=>J(i.shouldUseVirtualFocus),allowsTabNavigation:()=>J(i.allowsTabNavigation),isVirtualized:()=>i.virtualized,scrollToKey:()=>i.scrollToItem},()=>t,()=>i.scrollRef?.()),c={listState:o,generateId:Ce(()=>a.id),shouldUseVirtualFocus:()=>r.shouldUseVirtualFocus,shouldSelectOnPressUp:()=>r.shouldSelectOnPressUp,shouldFocusOnHover:()=>r.shouldFocusOnHover,isVirtualized:()=>i.virtualized};return g(wt.Provider,{value:c,get children(){return g(N,O({as:`ul`,ref(e){var n=Fe(e=>t=e,i.ref);typeof n==`function`&&n(e)},role:`listbox`,get tabIndex(){return s.tabIndex()},get"aria-multiselectable"(){return o().selectionManager().selectionMode()===`multiple`||void 0},get onKeyDown(){return H([i.onKeyDown,s.onKeyDown])},get onMouseDown(){return H([i.onMouseDown,s.onMouseDown])},get onFocusIn(){return H([i.onFocusIn,s.onFocusIn])},get onFocusOut(){return H([i.onFocusOut,s.onFocusOut])}},a,{get children(){return g(k,{get when(){return!i.virtualized},get fallback(){return i.children?.(o().collection)},get children(){return g(pt,{get each(){return[...o().collection()]},by:`key`,children:e=>g(Ve,{get children(){return[g(S,{get when(){return e().type===`section`},get children(){return i.renderSection?.(e())}}),g(S,{get when(){return e().type===`item`},get children(){return i.renderItem?.(e())}})]}})})}})}}))}})}function Nt(e){return g(N,O({as:`li`,role:`presentation`},e))}var Pt=Object.assign(Mt,{Item:Ot,ItemDescription:kt,ItemIndicator:At,ItemLabel:jt,Section:Nt}),Ft=[`id`,`aria-label`,`aria-labelledby`,`aria-describedby`];function It(e){let t=_t(),n=W({id:t.generateId(`field`)},e);return K(()=>B(t.registerField(J(n.id)))),{fieldProps:{id:()=>J(n.id),ariaLabel:()=>J(n[`aria-label`]),ariaLabelledBy:()=>t.getAriaLabelledBy(J(n.id),J(n[`aria-label`]),J(n[`aria-labelledby`])),ariaDescribedBy:()=>t.getAriaDescribedBy(J(n[`aria-describedby`]))}}}function Lt(e){let t,n=_t(),r=W({id:n.generateId(`label`)},e),[i,a]=G(r,[`ref`]),o=_(()=>t,()=>`label`);return m(()=>B(n.registerLabel(a.id))),g(N,O({as:`label`,ref(e){var n=Fe(e=>t=e,i.ref);typeof n==`function`&&n(e)},get for(){return u(()=>o()===`label`)()?n.fieldId():void 0}},()=>n.dataset(),a))}function Rt(e,n){m(t(e,e=>{if(e==null)return;let t=zt(e);t!=null&&(t.addEventListener(`reset`,n,{passive:!0}),B(()=>{t.removeEventListener(`reset`,n)}))}))}function zt(e){return Bt(e)?e.form:e.closest(`form`)}function Bt(e){return e.matches(`textarea, input, select, button`)}function Vt(e){let t=_t(),n=W({id:t.generateId(`error-message`)},e),[r,i]=G(n,[`forceMount`]),a=()=>t.validationState()===`invalid`;return m(()=>{a()&&B(t.registerErrorMessage(i.id))}),g(k,{get when(){return r.forceMount||a()},get children(){return g(N,O({as:`div`},()=>t.dataset(),i))}})}h({},{Arrow:()=>d,Content:()=>Wt,Description:()=>vt,ErrorMessage:()=>Vt,HiddenSelect:()=>Gt,Icon:()=>Kt,Item:()=>Ot,ItemDescription:()=>kt,ItemIndicator:()=>At,ItemLabel:()=>jt,Label:()=>qt,Listbox:()=>Jt,Portal:()=>Yt,Root:()=>Zt,Section:()=>Nt,Select:()=>tn,Trigger:()=>Qt,Value:()=>$t,useSelectContext:()=>Ut});var Ht=I();function Ut(){let e=V(Ht);if(e===void 0)throw Error("[kobalte]: `useSelectContext` must be used within a `Select` component");return e}function Wt(e){let t,r=Ut(),[i,a]=G(e,[`ref`,`style`,`onCloseAutoFocus`,`onFocusOutside`]),o=e=>{r.close()},s=e=>{i.onFocusOutside?.(e),r.isOpen()&&r.isModal()&&e.preventDefault()};return n({isDisabled:()=>!(r.isOpen()&&r.isModal()),targets:()=>t?[t]:[]}),Ie({element:()=>t??null,enabled:()=>r.contentPresent()&&r.preventScroll()}),_e({trapFocus:()=>r.isOpen()&&r.isModal(),onMountAutoFocus:e=>{e.preventDefault()},onUnmountAutoFocus:e=>{i.onCloseAutoFocus?.(e),e.defaultPrevented||(Oe(r.triggerRef()),e.preventDefault())}},()=>t),g(k,{get when(){return r.contentPresent()},get children(){return g(re.Positioner,{get children(){return g(ye,O({ref(e){var n=Fe(e=>{r.setContentRef(e),t=e},i.ref);typeof n==`function`&&n(e)},get disableOutsidePointerEvents(){return u(()=>!!r.isModal())()&&r.isOpen()},get excludedElements(){return[r.triggerRef]},get style(){return ze({"--kb-select-content-transform-origin":`var(--kb-popper-content-transform-origin)`,position:`relative`},i.style)},onEscapeKeyDown:o,onFocusOutside:s,get onDismiss(){return r.close}},()=>r.dataset(),a))}})}})}function Gt(e){let t=Ut();return g(xt,O({get collection(){return t.listState().collection()},get selectionManager(){return t.listState().selectionManager()},get isOpen(){return t.isOpen()},get isMultiple(){return t.isMultiple()},get isVirtualized(){return t.isVirtualized()},focusTrigger:()=>t.triggerRef()?.focus()},e))}function Kt(e){let t=Ut(),n=W({children:`▼`},e);return g(N,O({as:`span`,"aria-hidden":`true`},()=>t.dataset(),n))}function qt(e){let t=Ut(),[n,r]=G(e,[`onClick`]);return g(Lt,O({as:`span`,onClick:e=>{q(e,n.onClick),t.isDisabled()||t.triggerRef()?.focus()}},r))}function Jt(e){let t=Ut(),n=W({id:t.generateId(`listbox`)},e),[r,i]=G(n,[`ref`,`id`,`onKeyDown`]);return m(()=>B(t.registerListboxId(r.id))),g(Mt,O({ref(e){var n=Fe(t.setListboxRef,r.ref);typeof n==`function`&&n(e)},get id(){return r.id},get state(){return t.listState()},get virtualized(){return t.isVirtualized()},get autoFocus(){return t.autoFocus()},shouldSelectOnPressUp:!0,shouldFocusOnHover:!0,get shouldFocusWrap(){return t.shouldFocusWrap()},get disallowTypeAhead(){return t.disallowTypeAhead()},get"aria-labelledby"(){return t.listboxAriaLabelledBy()},get renderItem(){return t.renderItem},get renderSection(){return t.renderSection},onKeyDown:e=>{q(e,r.onKeyDown),e.key===`Escape`&&e.preventDefault()}},i))}function Yt(e){let t=Ut();return g(k,{get when(){return t.contentPresent()},get children(){return g(A,e)}})}function Xt(e){let n=`select-${L()}`,r=W({id:n,selectionMode:`single`,disallowEmptySelection:!1,closeOnSelection:e.selectionMode===`single`,allowDuplicateSelectionEvents:!0,gutter:8,sameWidth:!0,modal:!1},e),[i,a,o,s]=G(r,`itemComponent.sectionComponent.open.defaultOpen.onOpenChange.value.defaultValue.onChange.placeholder.options.optionValue.optionTextValue.optionDisabled.optionGroupChildren.keyboardDelegate.allowDuplicateSelectionEvents.disallowEmptySelection.closeOnSelection.disallowTypeAhead.shouldFocusWrap.selectionBehavior.selectionMode.virtualized.modal.preventScroll.forceMount`.split(`.`),[`getAnchorRect`,`placement`,`gutter`,`shift`,`flip`,`slide`,`overlap`,`sameWidth`,`fitViewport`,`hideWhenDetached`,`detachedPadding`,`arrowPadding`,`overflowPadding`],mt),[c,l]=R(),[u,d]=R(),[f,h]=R(),[_,v]=R(),[y,ee]=R(),[x,S]=R(),[w,te]=R(),[ne,E]=R(!0),D=e=>{let t=i.optionValue;return String(t==null?e:Ne(t)?t(e):e[t])},ae=b(()=>{let e=i.optionGroupChildren;return e==null?i.options:i.options.flatMap(t=>t[e]??t)}),k=b(()=>ae().map(e=>D(e))),A=e=>[...e].map(e=>ae().find(t=>D(t)===e)).filter(e=>e!=null),M=T({open:()=>i.open,defaultOpen:()=>i.defaultOpen,onOpenChange:e=>i.onOpenChange?.(e)}),P=p({selectedKeys:()=>i.value==null?i.value:i.value.map(D),defaultSelectedKeys:()=>i.defaultValue==null?i.defaultValue:i.defaultValue.map(D),onSelectionChange:e=>{i.onChange?.(A(e)),i.closeOnSelection&&z()},allowDuplicateSelectionEvents:()=>J(i.allowDuplicateSelectionEvents),disallowEmptySelection:()=>J(i.disallowEmptySelection),selectionBehavior:()=>J(i.selectionBehavior),selectionMode:()=>i.selectionMode,dataSource:()=>i.options??[],getKey:()=>i.optionValue,getTextValue:()=>i.optionTextValue,getDisabled:()=>i.optionDisabled,getSectionChildren:()=>i.optionGroupChildren}),F=b(()=>A(P.selectionManager().selectedKeys())),I=e=>{P.selectionManager().toggleSelection(D(e))},{present:ce}=oe({show:()=>i.forceMount||M.isOpen(),element:()=>y()??null}),le=()=>{let e=x();e&&Oe(e)},ue=e=>{if(i.options.length<=0)return;E(e),M.open();let t=P.selectionManager().firstSelectedKey();t??(e===`first`?t=P.collection().getFirstKey():e===`last`&&(t=P.collection().getLastKey())),le(),P.selectionManager().setFocused(!0),P.selectionManager().setFocusedKey(t)},z=()=>{M.close(),P.selectionManager().setFocused(!1),P.selectionManager().setFocusedKey(void 0)},de=e=>{M.isOpen()?z():ue(e)},{formControlContext:fe}=ht(o);Rt(_,()=>{let e=i.defaultValue?[...i.defaultValue].map(D):new se;P.selectionManager().setSelectedKeys(e)});let pe=ie({usage:`search`,sensitivity:`base`}),me=b(()=>J(i.keyboardDelegate)||new C(P.collection,void 0,pe)),B=e=>i.itemComponent?.({item:e}),he=e=>i.sectionComponent?.({section:e});m(t([k],([e])=>{let t=[...P.selectionManager().selectedKeys()].filter(t=>e.includes(t));P.selectionManager().setSelectedKeys(t)},{defer:!0}));let ge=b(()=>({"data-expanded":M.isOpen()?``:void 0,"data-closed":M.isOpen()?void 0:``})),V={dataset:ge,isOpen:M.isOpen,isDisabled:()=>fe.isDisabled()??!1,isMultiple:()=>J(i.selectionMode)===`multiple`,isVirtualized:()=>i.virtualized??!1,isModal:()=>i.modal??!1,preventScroll:()=>i.preventScroll??V.isModal(),disallowTypeAhead:()=>i.disallowTypeAhead??!1,shouldFocusWrap:()=>i.shouldFocusWrap??!1,selectedOptions:F,contentPresent:ce,autoFocus:ne,triggerRef:_,listState:()=>P,keyboardDelegate:me,triggerId:c,valueId:u,listboxId:f,listboxAriaLabelledBy:w,setListboxAriaLabelledBy:te,setTriggerRef:v,setContentRef:ee,setListboxRef:S,open:ue,close:z,toggle:de,placeholder:()=>i.placeholder,renderItem:B,renderSection:he,removeOptionFromSelection:I,generateId:Ce(()=>J(o.id)),registerTriggerId:j(l),registerValueId:j(d),registerListboxId:j(h)};return g(gt.Provider,{value:fe,get children(){return g(Ht.Provider,{value:V,get children(){return g(re,O({anchorRef:_,contentRef:y},a,{get children(){return g(N,O({as:`div`,role:`group`,get id(){return J(o.id)}},()=>fe.dataset(),ge,s))}}))}})}})}function Zt(e){let[t,n]=G(e,[`value`,`defaultValue`,`onChange`,`multiple`]),r=b(()=>t.value==null||t.multiple?t.value:[t.value]),i=b(()=>t.defaultValue==null||t.multiple?t.defaultValue:[t.defaultValue]);return g(Xt,O({get value(){return r()},get defaultValue(){return i()},onChange:e=>{e!==r()&&(t.multiple?t.onChange?.(e??[]):t.onChange?.(e[0]??null))},get selectionMode(){return t.multiple?`multiple`:`single`}},n))}function Qt(e){let t=_t(),n=Ut(),r=W({id:n.generateId(`trigger`)},e),[i,a,o]=G(r,[`ref`,`disabled`,`onPointerDown`,`onClick`,`onKeyDown`,`onFocus`,`onBlur`],Ft),c=()=>n.listState().selectionManager(),l=()=>n.keyboardDelegate(),d=()=>i.disabled||n.isDisabled(),{fieldProps:f}=It(a),{typeSelectHandlers:p}=y({keyboardDelegate:l,selectionManager:c,onTypeSelect:e=>c().select(e)}),h=()=>[n.listboxAriaLabelledBy(),n.valueId()].filter(Boolean).join(` `)||void 0;return m(()=>B(n.registerTriggerId(f.id()))),m(()=>{n.setListboxAriaLabelledBy([f.ariaLabelledBy(),f.ariaLabel()&&!f.ariaLabelledBy()?f.id():null].filter(Boolean).join(` `)||void 0)}),g(s,O({ref(e){var t=Fe(n.setTriggerRef,i.ref);typeof t==`function`&&t(e)},get id(){return f.id()},get disabled(){return d()},"aria-haspopup":`listbox`,get"aria-expanded"(){return n.isOpen()},get"aria-controls"(){return u(()=>!!n.isOpen())()?n.listboxId():void 0},get"aria-label"(){return f.ariaLabel()},get"aria-labelledby"(){return h()},get"aria-describedby"(){return f.ariaDescribedBy()},onPointerDown:e=>{q(e,i.onPointerDown),e.currentTarget.dataset.pointerType=e.pointerType,!d()&&e.pointerType!==`touch`&&e.button===0&&(e.preventDefault(),n.toggle(!0))},onClick:e=>{q(e,i.onClick),!d()&&e.currentTarget.dataset.pointerType===`touch`&&n.toggle(!0)},onKeyDown:e=>{if(q(e,i.onKeyDown),!d())switch(q(e,p.onKeyDown),e.key){case`Enter`:case` `:case`ArrowDown`:e.stopPropagation(),e.preventDefault(),n.toggle(`first`);break;case`ArrowUp`:e.stopPropagation(),e.preventDefault(),n.toggle(`last`);break;case`ArrowLeft`:{if(e.preventDefault(),n.isMultiple())return;let t=c().firstSelectedKey(),r=t==null?l().getFirstKey?.():l().getKeyAbove?.(t);r!=null&&c().select(r);break}case`ArrowRight`:{if(e.preventDefault(),n.isMultiple())return;let t=c().firstSelectedKey(),r=t==null?l().getFirstKey?.():l().getKeyBelow?.(t);r!=null&&c().select(r);break}}},onFocus:e=>{q(e,i.onFocus),!c().isFocused()&&c().setFocused(!0)},onBlur:e=>{q(e,i.onBlur),!n.isOpen()&&c().setFocused(!1)}},()=>n.dataset(),()=>t.dataset(),o))}function $t(e){let t=_t(),n=Ut(),r=W({id:n.generateId(`value`)},e),[i,a]=G(r,[`id`,`children`]),o=()=>n.listState().selectionManager(),s=()=>{let e=o().selectedKeys();return e.size===1&&e.has(``)?!0:o().isEmpty()};return m(()=>B(n.registerValueId(i.id))),g(N,O({as:`span`,get id(){return i.id},get"data-placeholder-shown"(){return s()?``:void 0}},()=>t.dataset(),a,{get children(){return g(k,{get when(){return!s()},get fallback(){return n.placeholder()},get children(){return g(en,{state:{selectedOption:()=>n.selectedOptions()[0],selectedOptions:()=>n.selectedOptions(),remove:e=>n.removeOptionFromSelection(e),clear:()=>o().clearSelection()},get children(){return i.children}})}})}}))}function en(e){let t=F(()=>{let t=e.children;return Ne(t)?t(e.state):t});return u(t)}var tn=Object.assign(Zt,{Arrow:d,Content:Wt,Description:vt,ErrorMessage:Vt,HiddenSelect:Gt,Icon:Kt,Item:Ot,ItemDescription:kt,ItemIndicator:At,ItemLabel:jt,Label:qt,Listbox:Jt,Portal:Yt,Section:Nt,Trigger:Qt,Value:$t}),nn=Symbol(`store-raw`),rn=Symbol(`store-node`),an=Symbol(`store-has`),on=Symbol(`store-self`);function sn(e){let t=e[D];if(!t&&(Object.defineProperty(e,D,{value:t=new Proxy(e,hn)}),!Array.isArray(e))){let n=Object.keys(e),r=Object.getOwnPropertyDescriptors(e),i=Object.getPrototypeOf(e),a=i!==null&&typeof e==`object`&&!!e&&!Array.isArray(e)&&i!==Object.prototype;if(a){let e=Object.getOwnPropertyDescriptors(i);n.push(...Object.keys(e)),Object.assign(r,e)}for(let i=0,o=n.length;i<o;i++){let o=n[i];a&&o===`constructor`||r[o].get&&Object.defineProperty(e,o,{configurable:!0,enumerable:r[o].enumerable,get:r[o].get.bind(t)})}}return t}function cn(e){let t;return typeof e==`object`&&!!e&&(e[D]||!(t=Object.getPrototypeOf(e))||t===Object.prototype||Array.isArray(e))}function ln(e,t=new Set){let n,r,i,a;if(n=e!=null&&e[nn])return n;if(!cn(e)||t.has(e))return e;if(Array.isArray(e)){Object.isFrozen(e)?e=e.slice(0):t.add(e);for(let n=0,a=e.length;n<a;n++)i=e[n],(r=ln(i,t))!==i&&(e[n]=r)}else{Object.isFrozen(e)?e=Object.assign({},e):t.add(e);let n=Object.keys(e),o=Object.getOwnPropertyDescriptors(e);for(let s=0,c=n.length;s<c;s++)a=n[s],!o[a].get&&(i=e[a],(r=ln(i,t))!==i&&(e[a]=r))}return e}function un(e,t){let n=e[t];return n||Object.defineProperty(e,t,{value:n=Object.create(null)}),n}function dn(e,t,n){if(e[t])return e[t];let[r,i]=R(n,{equals:!1,internal:!0});return r.$=i,e[t]=r}function fn(e,t){let n=Reflect.getOwnPropertyDescriptor(e,t);return!n||n.get||!n.configurable||t===D||t===rn||(delete n.value,delete n.writable,n.get=()=>e[D][t]),n}function pn(e){le()&&dn(un(e,rn),on)()}function mn(e){return pn(e),Reflect.ownKeys(e)}var hn={get(e,t,n){if(t===nn)return e;if(t===D)return n;if(t===f)return pn(e),n;let r=un(e,rn),i=r[t],a=i?i():e[t];if(t===rn||t===an||t===`__proto__`)return a;if(!i){let n=Object.getOwnPropertyDescriptor(e,t);le()&&(typeof a!=`function`||Object.prototype.hasOwnProperty.call(e,t))&&!(n&&n.get)&&(a=dn(r,t,a)())}return cn(a)?sn(a):a},has(e,t){return t===nn||t===D||t===f||t===rn||t===an||t===`__proto__`||(le()&&dn(un(e,an),t)(),t in e)},set(){return!0},deleteProperty(){return!0},ownKeys:mn,getOwnPropertyDescriptor:fn};function Y(e,t,n,r=!1){if(t===`__proto__`||!r&&e[t]===n)return;let i=e[t],a=e.length;n===void 0?(delete e[t],e[an]&&e[an][t]&&i!==void 0&&e[an][t].$()):(e[t]=n,e[an]&&e[an][t]&&i===void 0&&e[an][t].$());let o=un(e,rn),s;if((s=dn(o,t,i))&&s.$(()=>n),Array.isArray(e)&&e.length!==a){for(let t=e.length;t<a;t++)(s=o[t])&&s.$();(s=dn(o,`length`,a))&&s.$(e.length)}(s=o[on])&&s.$()}function gn(e,t){let n=Object.keys(t);for(let r=0;r<n.length;r+=1){let i=n[r];_n(i)||Y(e,i,t[i])}}function _n(e){return e===`__proto__`||e===`constructor`||e===`prototype`}function vn(e,t){if(typeof t==`function`&&(t=t(e)),t=ln(t),Array.isArray(t)){if(e===t)return;let n=0,r=t.length;for(;n<r;n++){let r=t[n];e[n]!==r&&Y(e,n,r)}Y(e,`length`,r)}else gn(e,t)}function yn(e,t,n=[]){let r,i=e;if(t.length>1){r=t.shift();let a=typeof r,o=Array.isArray(e);if(a===`string`&&(r===`__proto__`||t.length>1&&_n(r)))return;if(Array.isArray(r)){for(let i=0;i<r.length;i++)yn(e,[r[i]].concat(t),n);return}if(o&&a===`function`){for(let i=0;i<e.length;i++)r(e[i],i)&&yn(e,[i].concat(t),n);return}if(o&&a===`object`){let{from:i=0,to:a=e.length-1,by:o=1}=r;for(let r=i;r<=a;r+=o)yn(e,[r].concat(t),n);return}if(t.length>1){yn(e[r],t,[r].concat(n));return}i=e[r],n=[r].concat(n)}let a=t[0];typeof a==`function`&&(a=a(i,n),a===i)||(r!==void 0||a!=null)&&(a=ln(a),r===void 0||cn(i)&&cn(a)&&!Array.isArray(a)?gn(i,a):Y(e,r,a))}function bn(...[e,t]){let n=ln(e||{}),r=Array.isArray(n),i=sn(n);function o(...e){a(()=>{r&&e.length===1?vn(n,e[0]):yn(n,e)})}return[i,o]}var xn=Symbol(`store-root`);function Sn(e){return e===`__proto__`||e===`constructor`||e===`prototype`}function Cn(e,t,n,r,i){if(Sn(n))return;let a=t[n];if(e===a)return;let o=Array.isArray(e);if(n!==xn&&(!cn(e)||!cn(a)||o!==Array.isArray(a)||i&&e[i]!==a[i])){Y(t,n,e);return}if(o){if(e.length&&a.length&&(!r||i&&e[0]&&e[0][i]!=null)){let t,n,o,s,c,l,u,d;for(o=0,s=Math.min(a.length,e.length);o<s&&(a[o]===e[o]||i&&a[o]&&e[o]&&a[o][i]&&a[o][i]===e[o][i]);o++)Cn(e[o],a,o,r,i);let f=Array(e.length),p=new Map;for(s=a.length-1,c=e.length-1;s>=o&&c>=o&&(a[s]===e[c]||i&&a[s]&&e[c]&&a[s][i]&&a[s][i]===e[c][i]);s--,c--)f[c]=a[s];if(o>c||o>s){for(n=o;n<=c;n++)Y(a,n,e[n]);for(;n<e.length;n++)Y(a,n,f[n]),Cn(e[n],a,n,r,i);a.length>e.length&&Y(a,`length`,e.length);return}for(u=Array(c+1),n=c;n>=o;n--)l=e[n],d=i&&l?l[i]:l,t=p.get(d),u[n]=t===void 0?-1:t,p.set(d,n);for(t=o;t<=s;t++)l=a[t],d=i&&l?l[i]:l,n=p.get(d),n!==void 0&&n!==-1&&(f[n]=a[t],n=u[n],p.set(d,n));for(n=o;n<e.length;n++)n in f?(Y(a,n,f[n]),Cn(e[n],a,n,r,i)):Y(a,n,e[n])}else for(let t=0,n=e.length;t<n;t++)Cn(e[t],a,t,r,i);a.length>e.length&&Y(a,`length`,e.length);return}let s=Object.keys(e);for(let t=0,n=s.length;t<n;t++)Sn(s[t])||Cn(e[s[t]],a,s[t],r,i);let c=Object.keys(a);for(let t=0,n=c.length;t<n;t++)e[c[t]]===void 0&&Y(a,c[t],void 0)}function wn(e,t={}){let{merge:n,key:r=`id`}=t,i=ln(e);return e=>{if(!cn(e)||!cn(i))return i;let t=Cn(i,{[xn]:e},xn,n,r);return t===void 0?e:t}}var Tn=new WeakMap,En={get(e,t){if(t===nn)return e;let n=e[t];if(t===D||t===f||t===rn||t===an||t===`__proto__`)return n;let r;return cn(n)?Tn.get(n)||(Tn.set(n,r=new Proxy(n,En)),r):n},set(e,t,n){return Y(e,t,ln(n)),!0},deleteProperty(e,t){return Y(e,t,void 0,!0),!0}};function Dn(e){return t=>{if(cn(t)){let n;(n=Tn.get(t))||Tn.set(t,n=new Proxy(t,En)),e(n)}return t}}var On=[`idle`,`scrolling`].flatMap(e=>[!1,!0].flatMap(t=>[!1,!0].flatMap(n=>[!1,!0].map(r=>Object.freeze({status:e,hovered:t,verticalOverflow:n,horizontalOverflow:r}))))),kn=Object.freeze({status:`disposed`}),An=Zn(`idle`,!1,!1,!1),jn=Object.freeze({type:`scrolled`}),Mn=Object.freeze({type:`idle.elapsed`});Object.freeze({type:`hover.changed`,hovered:!0}),Object.freeze({type:`hover.changed`,hovered:!1});var Nn=Object.freeze({type:`disposed`}),Pn=[!1,!0].flatMap(e=>[!1,!0].map(t=>Object.freeze({type:`overflow.changed`,vertical:e,horizontal:t}))),X=Object.freeze([]),Fn=Object.freeze([`reset-idle-timer`]),In=Object.freeze([`clear-idle-timer`]),Ln=Object.freeze([`release-capture`]),Rn=Object.freeze([`release-capture`,`reset-idle-timer`]),zn=Object.freeze([`release-capture`,`clear-idle-timer`]),Bn=new WeakMap([...On,kn].map(e=>[e,Object.freeze({state:e,effects:X})])),Vn=new Map(On.map(e=>[e,Object.freeze({state:e,effects:Fn})]));function Hn(e,t){return Pn[(e?2:0)+ +!!t]}function Un(e,t){return e.status===`disposed`?Z(e,X):t.type===`disposed`?Z(kn,e.status===`dragging`?zn:e.status===`scrolling`?In:X):e.status===`dragging`?Jn(e,t):qn(e,t)}function Wn(e){return e.status!==`disposed`&&e.verticalOverflow}function Gn(e){return e.status===`scrolling`}function Kn(e){return e.status===`dragging`?e.axis:void 0}function qn(e,t){switch(t.type){case`hover.changed`:return Z(Zn(e.status,t.hovered,e.verticalOverflow,e.horizontalOverflow),X);case`scrolled`:return!e.verticalOverflow&&!e.horizontalOverflow?Z(e,X):Z(Zn(`scrolling`,e.hovered,e.verticalOverflow,e.horizontalOverflow),Fn);case`idle.elapsed`:return e.status===`scrolling`?Z(Zn(`idle`,e.hovered,e.verticalOverflow,e.horizontalOverflow),X):Z(e,X);case`overflow.changed`:return e.status===`scrolling`&&!t.vertical&&!t.horizontal?Z(Zn(`idle`,e.hovered,!1,!1),In):Z(Zn(e.status,e.hovered,t.vertical,t.horizontal),X);case`drag.started`:return(t.axis===`vertical`?e.verticalOverflow:e.horizontalOverflow)?{state:{status:`dragging`,axis:t.axis,pointerId:t.pointerId,grabOffset:t.grabOffset,rtl:t.rtl,hovered:e.hovered,scrolled:e.status===`scrolling`,verticalOverflow:e.verticalOverflow,horizontalOverflow:e.horizontalOverflow},effects:e.status===`scrolling`?In:X}:Z(e,X);case`drag.ended`:return Z(e,X)}}function Jn(e,t){switch(t.type){case`hover.changed`:return t.hovered===e.hovered?Z(e,X):Z({...e,hovered:t.hovered},X);case`scrolled`:return e.scrolled?Z(e,X):Z({...e,scrolled:!0},X);case`overflow.changed`:return(e.axis===`vertical`?t.vertical:t.horizontal)?t.vertical===e.verticalOverflow&&t.horizontal===e.horizontalOverflow?Z(e,X):Z({...e,verticalOverflow:t.vertical,horizontalOverflow:t.horizontal},X):Yn(e,t.vertical,t.horizontal);case`drag.ended`:return t.pointerId===e.pointerId?Yn(e,e.verticalOverflow,e.horizontalOverflow):Z(e,X);case`idle.elapsed`:case`drag.started`:return Z(e,X)}}function Yn(e,t,n){return e.scrolled&&(t||n)?Z(Zn(`scrolling`,e.hovered,t,n),Rn):Z(Zn(`idle`,e.hovered,t,n),Ln)}function Z(e,t){return t===X?Bn.get(e)??Xn(e):(t===Fn?Vn.get(e):void 0)??{state:e,effects:t}}function Xn(e){let t=Object.freeze({state:e,effects:X});return Bn.set(e,t),t}function Zn(e,t,n,r){return On[(e===`scrolling`?8:0)+(t?4:0)+(n?2:0)+ +!!r]}var Qn=w(`<div data-slot=menu-scroll-thumb aria-hidden=true>`),$n=w(`<div data-component=menu-scroll><div data-slot=menu-scroll-viewport><div data-slot=menu-scroll-content>`);function er(e){let[t,n]=G(e,[`class`,`children`,`viewportClass`,`viewportRef`,`onScroll`]),[a,s]=bn({size:0,start:4}),[c,l]=R(An),u,d,f,p,m=0,h=0,_=0,v=!1,y=!1,ee=()=>{p=void 0,b(Mn)},b=e=>{let t=De(c),n=Un(t,e);n.state!==t&&l(n.state);for(let e of n.effects)e===`release-capture`?t.status===`dragging`&&f?.hasPointerCapture(t.pointerId)&&f.releasePointerCapture(t.pointerId):(clearTimeout(p),p=e===`reset-idle-timer`?setTimeout(ee,800):void 0)},x=e=>{s(`start`,4+(_>0?e/_*(m-h):0))},S=()=>{let e=u.clientHeight,t=u.scrollHeight,n=Math.max(0,e-8),r=Math.min(n,Math.max(24,e/Math.max(1,t)*n)),i=t-e;m=n,h=r,_=i,v=!0,s(`size`,r),x(u.scrollTop),b(Hn(i>0,!1))},C=e=>b({type:`drag.ended`,pointerId:e.pointerId});return Ae(()=>{i([u,d],S);let e=()=>{y=!0},t=()=>{y=!1};u.addEventListener(`pointermove`,e,{passive:!0}),u.addEventListener(`pointerdown`,e,{passive:!0}),u.addEventListener(`keydown`,t),B(()=>{u.removeEventListener(`pointermove`,e),u.removeEventListener(`pointerdown`,e),u.removeEventListener(`keydown`,t)})}),B(()=>b(Nn)),(()=>{var e=$n(),i=e.firstChild,s=i.firstChild;ne(e=>{u=e,t.viewportRef?.(e)},i),r(i,O(n,{"data-scrollable":``,get class(){return t.viewportClass},onScroll:e=>{let n=u.scrollTop;t.onScroll?.(e),v&&x(n),v||S(),b(jn)},onFocusIn:e=>{!y&&e.target!==u&&e.target.scrollIntoView({block:`nearest`,inline:`nearest`})}}),!1,!0);var l=d;return typeof l==`function`?ne(l,s):d=s,M(s,()=>t.children),M(e,g(k,{get when(){return Wn(c())},get children(){var e=Qn();e.addEventListener(`lostpointercapture`,C),e.addEventListener(`pointercancel`,C),e.$$pointerup=C,e.$$pointermove=e=>{let t=De(c);if(t.status!==`dragging`||t.pointerId!==e.pointerId)return;if(e.isTrusted&&!(e.buttons&1))return C(e);let n=u.clientHeight-8-a.size;n<=0||(u.scrollTop=(e.clientY-u.getBoundingClientRect().top-4-t.grabOffset)/n*(u.scrollHeight-u.clientHeight))},e.$$pointerdown=e=>{e.button===0&&(e.preventDefault(),e.stopPropagation(),b({type:`drag.started`,axis:`vertical`,pointerId:e.pointerId,grabOffset:e.clientY-e.currentTarget.getBoundingClientRect().top,rtl:!1}),e.isTrusted&&Kn(De(c))===`vertical`&&e.currentTarget.setPointerCapture(e.pointerId))};var t=f;return typeof t==`function`?ne(t,e):f=e,K(t=>{var n=`${a.size}px`,r=`translateY(${a.start}px)`;return n!==t.e&&be(e,`height`,t.e=n),r!==t.t&&be(e,`transform`,t.t=r),t},{e:void 0,t:void 0}),e}}),null),K(n=>{var r=Gn(c())?``:void 0,i=Kn(c())===`vertical`?``:void 0,a=t.class;return r!==n.e&&E(e,`data-scrolling`,n.e=r),i!==n.t&&E(e,`data-dragging`,n.t=i),a!==n.a&&o(e,n.a=a),n},{e:void 0,t:void 0,a:void 0}),e})()}Le([`pointerdown`,`pointermove`,`pointerup`]);var tr=Object.freeze({status:`closed`}),nr=Object.freeze({status:`idle`}),rr=Object.freeze({status:`committed`}),ir=Object.freeze({status:`disposed`}),ar=Object.freeze([]),or=Object.freeze([{type:`preview.revert`}]);function sr(e){return e?nr:tr}function cr(e,t){if(e.status===`disposed`)return{state:e,effects:ar};let n=e.status===`previewing`;if(t.type===`disposed`)return{state:ir,effects:n?or:ar};if(t.type===`open.changed`)return t.open?{state:e.status===`closed`||e.status===`committed`?nr:e,effects:ar}:{state:tr,effects:n?or:ar};if(t.type===`option.selected`){let r=n&&(t.key===void 0||e.key!==t.key)?or:ar;return t.closing?{state:e.status===`closed`?tr:rr,effects:r}:{state:nr,effects:r}}return e.status===`closed`||e.status===`committed`?{state:e,effects:ar}:t.previewable?n&&e.key===t.key?{state:e,effects:ar}:{state:{status:`previewing`,key:t.key},effects:[...n?or:ar,{type:`preview.apply`,key:t.key}]}:n?{state:nr,effects:or}:{state:e,effects:ar}}var lr=w(`<svg width=16 height=16 viewBox="0 0 16 16"fill=none xmlns=http://www.w3.org/2000/svg aria-hidden=true><path d="M11 9.5L8 6.5L5 9.5"stroke=currentColor stroke-width=1 stroke-linecap=round stroke-linejoin=round>`),ur=w(`<svg width=14 height=14 viewBox="0 0 16 16"fill=none xmlns=http://www.w3.org/2000/svg aria-hidden=true><path d="M3.53564 8.17857L6.39279 11.75L12.4642 4.25"stroke=currentColor stroke-width=1 stroke-linecap=round stroke-linejoin=round>`),dr=w(`<div data-slot=select-v2-value>`),fr=w(`<span data-slot=select-v2-chevron aria-hidden=true>`),pr=w(`<div data-slot=menu-v2-group-label>`);function mr(e,t){if(!t)return[{category:``,options:e}];let n=new Map;for(let r of e){let e=t(r),i=n.get(e);i?i.push(r):n.set(e,[r])}return[...n.entries()].map(([e,t])=>({category:e,options:t}))}var hr=()=>lr(),gr=()=>ur();function _r(e){let[n,r]=G(e,[`class`,`classList`,`placeholder`,`options`,`current`,`value`,`label`,`groupBy`,`onSelect`,`onHighlight`,`onOpenChange`,`children`,`invalid`,`numeric`,`appearance`,`surface`,`disabled`,`valueClass`,`contentClass`,`placement`,`gutter`,`sameWidth`,`flip`,`slide`,`fitViewport`]),i=sr(De(()=>r.open??r.defaultOpen??!1)),a,o,s,c,l=de(),d=e=>{let t=cr(i,e);i=t.state,t.effects.forEach(e=>{if(e.type===`preview.revert`){let e=o;return o=void 0,e?.()}o=a===void 0?void 0:n.onHighlight?.(a)})},f=e=>n.value?n.value(e):String(e),p=e=>{a=e,d({type:`highlight.changed`,key:f(e),previewable:!!n.onHighlight})};P(t(()=>r.open,e=>{e!==void 0&&d({type:`open.changed`,open:e})})),B(()=>d({type:`disposed`}));let m=b(()=>mr(n.options,n.groupBy));return g(Zt,O(r,{multiple:!1,allowDuplicateSelectionEvents:!1,get disabled(){return n.disabled},"data-component":`select-v2-root`,get placement(){return n.placement??`bottom-end`},get gutter(){return n.gutter??4},get sameWidth(){return n.sameWidth??!1},get flip(){return n.flip??!0},get slide(){return n.slide??!0},get fitViewport(){return n.fitViewport??!1},get value(){return n.current},get options(){return m()},optionValue:e=>n.value?n.value(e):String(e),optionTextValue:e=>n.label?n.label(e):String(e),optionGroupChildren:`options`,get placeholder(){return n.placeholder},sectionComponent:e=>g(Nt,{get children(){return g(k,{get when(){return e.section.rawValue.category},get children(){var t=pr();return M(t,()=>e.section.rawValue.category),t}})}}),itemComponent:e=>g(Ot,O(e,{"data-component":`menu-v2-item`,onPointerEnter:()=>p(e.item.rawValue),onPointerMove:()=>p(e.item.rawValue),onFocus:()=>p(e.item.rawValue),get children(){return[g(jt,{"data-slot":`menu-v2-item-content`,as:`span`,get children(){return u(()=>!!n.children)()?n.children(e.item.rawValue):u(()=>!!n.label)()?n.label(e.item.rawValue):String(e.item.rawValue)}}),g(At,{"data-slot":`menu-v2-item-indicator`,forceMount:!0,get children(){return g(gr,{})}})]}})),onChange:e=>{let t=e==null?null:Array.isArray(e)?e[0]??null:e;d({type:`option.selected`,key:t===null?void 0:f(t),closing:r.closeOnSelection??!0}),n.onSelect?.(t)},onOpenChange:e=>{l.openChanged(e),r.open===void 0&&d({type:`open.changed`,open:e}),n.onOpenChange?.(e)},get children(){return[g(Qt,{ref(e){var t=c;typeof t==`function`?t(e):c=e},as:`div`,get"aria-label"(){return e[`aria-label`]},get"aria-labelledby"(){return e[`aria-labelledby`]},"data-component":`select-v2`,get"data-appearance"(){return n.appearance??`inline`},get"data-surface"(){return u(()=>!!(n.appearance&&n.appearance!==`inline`))()?n.surface??`base`:void 0},get"data-invalid"(){return n.invalid?``:void 0},get"data-numeric"(){return n.numeric?``:void 0},get disabled(){return n.disabled},get"data-disabled"(){return n.disabled?``:void 0},get classList(){return{...n.classList,[n.class??``]:!!n.class}},get children(){return[(()=>{var e=dr();return M(e,g($t,{"data-slot":`select-v2-value-text`,get class(){return n.valueClass},children:e=>{let t=e.selectedOption();return n.label&&t!=null?n.label(t):t==null?``:String(t)}})),e})(),(()=>{var e=fr();return M(e,g(hr,{})),e})()]}}),g(Yt,{get children(){return g(Wt,{get class(){return n.contentClass},"data-kb-top-layer":``,"data-component":`menu-v2-content`,"data-slot":`select-v2-content`,onCloseAutoFocus:e=>l.restore(e,c),get children(){return g(er,{viewportRef:e=>s=e,get children(){return g(Jt,{"data-slot":`select-v2-listbox`,scrollRef:()=>s})}})}})}})]}}))}h({},{Control:()=>br,Description:()=>xr,ErrorMessage:()=>Sr,Input:()=>Cr,Label:()=>wr,Root:()=>Tr,Switch:()=>Or,Thumb:()=>Dr,useSwitchContext:()=>yr});var vr=I();function yr(){let e=V(vr);if(e===void 0)throw Error("[kobalte]: `useSwitchContext` must be used within a `Switch` component");return e}function br(e){let t=_t(),n=yr(),r=W({id:n.generateId(`control`)},e),[i,a]=G(r,[`onClick`,`onKeyDown`]);return g(N,O({as:`div`,onClick:e=>{q(e,i.onClick),n.toggle(),n.inputRef()?.focus({preventScroll:!0})},onKeyDown:e=>{q(e,i.onKeyDown),e.key===je.Space&&(n.toggle(),n.inputRef()?.focus({preventScroll:!0}))}},()=>t.dataset(),()=>n.dataset(),a))}function xr(e){let t=yr();return g(vt,O(()=>t.dataset(),e))}function Sr(e){let t=yr();return g(Vt,O(()=>t.dataset(),e))}function Cr(e){let t=_t(),n=yr(),r=W({id:n.generateId(`input`)},e),[i,a,o]=G(r,[`ref`,`style`,`onChange`,`onFocus`,`onBlur`],Ft),{fieldProps:s}=It(a);return g(N,O({as:`input`,ref(e){var t=Fe(n.setInputRef,i.ref);typeof t==`function`&&t(e)},type:`checkbox`,role:`switch`,get id(){return s.id()},get name(){return t.name()},get value(){return n.value()},get checked(){return n.checked()},get required(){return t.isRequired()},get disabled(){return t.isDisabled()},get readonly(){return t.isReadOnly()},get style(){return ze({...ue},i.style)},get"aria-checked"(){return n.checked()},get"aria-label"(){return s.ariaLabel()},get"aria-labelledby"(){return s.ariaLabelledBy()},get"aria-describedby"(){return s.ariaDescribedBy()},get"aria-invalid"(){return t.validationState()===`invalid`||void 0},get"aria-required"(){return t.isRequired()||void 0},get"aria-disabled"(){return t.isDisabled()||void 0},get"aria-readonly"(){return t.isReadOnly()||void 0},onChange:e=>{q(e,i.onChange),e.stopPropagation();let t=e.target;n.setIsChecked(t.checked),t.checked=n.checked()},onFocus:e=>{q(e,i.onFocus),n.setIsFocused(!0)},onBlur:e=>{q(e,i.onBlur),n.setIsFocused(!1)}},()=>t.dataset(),()=>n.dataset(),o))}function wr(e){let t=yr();return g(Lt,O(()=>t.dataset(),e))}function Tr(e){let t,n=`switch-${L()}`,r=W({value:`on`,id:n},e),[i,a,o]=G(r,[`ref`,`children`,`value`,`checked`,`defaultChecked`,`onChange`,`onPointerDown`],mt),[s,c]=R(),[u,d]=R(!1),{formControlContext:f}=ht(a),p=l({isSelected:()=>i.checked,defaultIsSelected:()=>i.defaultChecked,onSelectedChange:e=>i.onChange?.(e),isDisabled:()=>f.isDisabled(),isReadOnly:()=>f.isReadOnly()});Rt(()=>t,()=>p.setIsSelected(i.defaultChecked??!1));let m=e=>{q(e,i.onPointerDown),u()&&e.preventDefault()},h=b(()=>({"data-checked":p.isSelected()?``:void 0})),_={value:()=>i.value,dataset:h,checked:()=>p.isSelected(),inputRef:s,generateId:Ce(()=>J(a.id)),toggle:()=>p.toggle(),setIsChecked:e=>p.setIsSelected(e),setIsFocused:d,setInputRef:c};return g(gt.Provider,{value:f,get children(){return g(vr.Provider,{value:_,get children(){return g(N,O({as:`div`,ref(e){var n=Fe(e=>t=e,i.ref);typeof n==`function`&&n(e)},role:`group`,get id(){return J(a.id)},onPointerDown:m},()=>f.dataset(),h,o,{get children(){return g(Er,{state:_,get children(){return i.children}})}}))}})}})}function Er(e){let t=F(()=>{let t=e.children;return Ne(t)?t(e.state):t});return u(t)}function Dr(e){let t=_t(),n=yr(),r=W({id:n.generateId(`thumb`)},e);return g(N,O({as:`div`},()=>t.dataset(),()=>n.dataset(),r))}var Or=Object.assign(Tr,{Control:br,Description:xr,ErrorMessage:Sr,Input:Cr,Label:wr,Thumb:Dr});function kr(e){let[t,n]=G(e,[`children`,`class`,`appearance`,`hideLabel`,`description`]);return g(Tr,O(n,{get class(){return t.class},"data-component":`switch`,get"data-appearance"(){return t.appearance??`compact`},get children(){return[g(Cr,{"data-slot":`switch-input`}),g(k,{get when(){return t.children},children:e=>g(wr,{"data-slot":`switch-label`,get classList(){return{"sr-only":t.hideLabel}},get children(){return e()}})}),g(k,{get when(){return t.description},get children(){return g(xr,{"data-slot":`switch-description`,get children(){return t.description}})}}),g(br,{"data-slot":`switch-control`,get children(){return g(Dr,{"data-slot":`switch-thumb`})}}),g(Sr,{"data-slot":`switch-error`})]}}))}var Ar=w(`<div><div class=sonner-spinner>`),jr=w(`<div class=sonner-loading-bar>`),Mr=w(`<svg xmlns=http://www.w3.org/2000/svg viewBox="0 0 20 20"fill=currentColor height=20 width=20><path fill-rule=evenodd d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.857-9.809a.75.75 0 00-1.214-.882l-3.483 4.79-1.88-1.88a.75.75 0 10-1.06 1.061l2.5 2.5a.75.75 0 001.137-.089l4-5.5z"clip-rule=evenodd>`),Nr=w(`<svg xmlns=http://www.w3.org/2000/svg viewBox="0 0 24 24"fill=currentColor height=20 width=20><path fill-rule=evenodd d="M9.401 3.003c1.155-2 4.043-2 5.197 0l7.355 12.748c1.154 2-.29 4.5-2.599 4.5H4.645c-2.309 0-3.752-2.5-2.598-4.5L9.4 3.003zM12 8.25a.75.75 0 01.75.75v3.75a.75.75 0 01-1.5 0V9a.75.75 0 01.75-.75zm0 8.25a.75.75 0 100-1.5.75.75 0 000 1.5z"clip-rule=evenodd>`),Pr=w(`<svg xmlns=http://www.w3.org/2000/svg viewBox="0 0 20 20"fill=currentColor height=20 width=20><path fill-rule=evenodd d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7-4a1 1 0 11-2 0 1 1 0 012 0zM9 9a.75.75 0 000 1.5h.253a.25.25 0 01.244.304l-.459 2.066A1.75 1.75 0 0010.747 15H11a.75.75 0 000-1.5h-.253a.25.25 0 01-.244-.304l.459-2.066A1.75 1.75 0 009.253 9H9z"clip-rule=evenodd>`),Fr=w(`<svg xmlns=http://www.w3.org/2000/svg viewBox="0 0 20 20"fill=currentColor height=20 width=20><path fill-rule=evenodd d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-8-5a.75.75 0 01.75.75v4.5a.75.75 0 01-1.5 0v-4.5A.75.75 0 0110 5zm0 10a1 1 0 100-2 1 1 0 000 2z"clip-rule=evenodd>`),Ir=w(`<svg xmlns=http://www.w3.org/2000/svg width=12 height=12 viewBox="0 0 24 24"fill=none stroke=currentColor stroke-width=1.5 stroke-linecap=round stroke-linejoin=round><line x1=18 y1=6 x2=6 y2=18></line><line x1=6 y1=6 x2=18 y2=18>`),Lr=w(`<div>`),Rr=w(`<button data-close-button>`),zr=w(`<div data-icon>`),Br=w(`<div data-description>`),Vr=w(`<li tabindex=0 data-sonner-toast><div data-content><div data-title>`),Hr=w(`<button data-button data-cancel>`),Ur=w(`<button data-button data-action>`),Wr=w(`<section tabindex=-1 aria-live=polite aria-relevant="additions text"aria-atomic=false data-react-aria-top-layer>`),Gr=w(`<ol tabindex=-1 data-sonner-toaster style=--width:356px>`);function Kr(e,{insertAt:t}={}){if(!e||typeof document>`u`)return;let n=document.head||document.getElementsByTagName(`head`)[0],r=document.createElement(`style`);r.type=`text/css`,t===`top`&&n.firstChild?n.insertBefore(r,n.firstChild):n.appendChild(r),r.styleSheet?r.styleSheet.cssText=e:r.appendChild(document.createTextNode(e))}Kr(`html[dir=ltr],
[data-sonner-toaster][dir=ltr] {
  --toast-icon-margin-start: -3px;
  --toast-icon-margin-end: 4px;
  --toast-svg-margin-start: -1px;
  --toast-svg-margin-end: 0px;
  --toast-button-margin-start: auto;
  --toast-button-margin-end: 0;
  --toast-close-button-start: 0;
  --toast-close-button-end: unset;
  --toast-close-button-transform: translate(-35%, -35%);
}
html[dir=rtl],
[data-sonner-toaster][dir=rtl] {
  --toast-icon-margin-start: 4px;
  --toast-icon-margin-end: -3px;
  --toast-svg-margin-start: 0px;
  --toast-svg-margin-end: -1px;
  --toast-button-margin-start: 0;
  --toast-button-margin-end: auto;
  --toast-close-button-start: unset;
  --toast-close-button-end: 0;
  --toast-close-button-transform: translate(35%, -35%);
}
[data-sonner-toaster] {
  position: fixed;
  width: var(--width);
  font-family:
    ui-sans-serif,
    system-ui,
    -apple-system,
    BlinkMacSystemFont,
    Segoe UI,
    Roboto,
    Helvetica Neue,
    Arial,
    Noto Sans,
    sans-serif,
    Apple Color Emoji,
    Segoe UI Emoji,
    Segoe UI Symbol,
    Noto Color Emoji;
  --gray1: hsl(0, 0%, 99%);
  --gray2: hsl(0, 0%, 97.3%);
  --gray3: hsl(0, 0%, 95.1%);
  --gray4: hsl(0, 0%, 93%);
  --gray5: hsl(0, 0%, 90.9%);
  --gray6: hsl(0, 0%, 88.7%);
  --gray7: hsl(0, 0%, 85.8%);
  --gray8: hsl(0, 0%, 78%);
  --gray9: hsl(0, 0%, 56.1%);
  --gray10: hsl(0, 0%, 52.3%);
  --gray11: hsl(0, 0%, 43.5%);
  --gray12: hsl(0, 0%, 9%);
  --border-radius: 8px;
  box-sizing: border-box;
  padding: 0;
  margin: 0;
  list-style: none;
  outline: none;
  z-index: 999999999;
  transition: transform 400ms ease;
}
@media (hover: none) and (pointer: coarse) {
  [data-sonner-toaster][data-lifted=true] {
    transform: none;
  }
}
[data-sonner-toaster][data-x-position=right] {
  right: var(--offset-right);
}
[data-sonner-toaster][data-x-position=left] {
  left: var(--offset-left);
}
[data-sonner-toaster][data-x-position=center] {
  left: 50%;
  transform: translateX(-50%);
}
[data-sonner-toaster][data-y-position=top] {
  top: var(--offset-top);
}
[data-sonner-toaster][data-y-position=bottom] {
  bottom: var(--offset-bottom);
}
[data-sonner-toast] {
  --y: translateY(100%);
  --lift-amount: calc(var(--lift) * var(--gap));
  z-index: var(--z-index);
  position: absolute;
  opacity: 0;
  transform: var(--y);
  touch-action: none;
  transition:
    transform 400ms,
    opacity 400ms,
    height 400ms,
    box-shadow 200ms;
  box-sizing: border-box;
  outline: none;
  overflow-wrap: anywhere;
}
[data-sonner-toast][data-styled=true] {
  padding: 16px;
  background: var(--normal-bg);
  border: 1px solid var(--normal-border);
  color: var(--normal-text);
  border-radius: var(--border-radius);
  box-shadow: 0px 4px 12px rgba(0, 0, 0, 0.1);
  width: var(--width);
  font-size: 13px;
  display: flex;
  align-items: center;
  gap: 6px;
}
[data-sonner-toast]:focus-visible {
  box-shadow: 0px 4px 12px rgba(0, 0, 0, 0.1), 0 0 0 2px rgba(0, 0, 0, 0.2);
}
[data-sonner-toast][data-y-position=top] {
  top: 0;
  --y: translateY(-100%);
  --lift: 1;
  --lift-amount: calc(1 * var(--gap));
}
[data-sonner-toast][data-y-position=bottom] {
  bottom: 0;
  --y: translateY(100%);
  --lift: -1;
  --lift-amount: calc(var(--lift) * var(--gap));
}
[data-sonner-toast][data-styled=true] [data-description] {
  font-weight: 400;
  line-height: 1.4;
  color: #3f3f3f;
}
[data-rich-colors=true][data-sonner-toast][data-styled=true] [data-description] {
  color: inherit;
}
[data-sonner-toaster][data-sonner-theme=dark] [data-description] {
  color: hsl(0, 0%, 91%);
}
[data-sonner-toast][data-styled=true] [data-title] {
  font-weight: 500;
  line-height: 1.5;
  color: inherit;
}
[data-sonner-toast][data-styled=true] [data-icon] {
  display: flex;
  height: 16px;
  width: 16px;
  position: relative;
  justify-content: flex-start;
  align-items: center;
  flex-shrink: 0;
  margin-left: var(--toast-icon-margin-start);
  margin-right: var(--toast-icon-margin-end);
}
[data-sonner-toast][data-promise=true] [data-icon] > svg {
  opacity: 0;
  transform: scale(0.8);
  transform-origin: center;
  animation: sonner-fade-in 300ms ease forwards;
}
[data-sonner-toast][data-styled=true] [data-icon] > * {
  flex-shrink: 0;
}
[data-sonner-toast][data-styled=true] [data-icon] svg {
  margin-left: var(--toast-svg-margin-start);
  margin-right: var(--toast-svg-margin-end);
}
[data-sonner-toast][data-styled=true] [data-content] {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
[data-sonner-toast][data-styled=true] [data-button] {
  border-radius: 4px;
  padding-left: 8px;
  padding-right: 8px;
  height: 24px;
  font-size: 12px;
  color: var(--normal-bg);
  background: var(--normal-text);
  margin-left: var(--toast-button-margin-start);
  margin-right: var(--toast-button-margin-end);
  border: none;
  font-weight: 500;
  cursor: pointer;
  outline: none;
  display: flex;
  align-items: center;
  flex-shrink: 0;
  transition: opacity 400ms, box-shadow 200ms;
}
[data-sonner-toast][data-styled=true] [data-button]:focus-visible {
  box-shadow: 0 0 0 2px rgba(0, 0, 0, 0.4);
}
[data-sonner-toast][data-styled=true] [data-button]:first-of-type {
  margin-left: var(--toast-button-margin-start);
  margin-right: var(--toast-button-margin-end);
}
[data-sonner-toast][data-styled=true] [data-cancel] {
  color: var(--normal-text);
  background: rgba(0, 0, 0, 0.08);
}
[data-sonner-toaster][data-sonner-theme=dark] [data-sonner-toast][data-styled=true] [data-cancel] {
  background: rgba(255, 255, 255, 0.3);
}
[data-sonner-toast][data-styled=true] [data-close-button] {
  position: absolute;
  left: var(--toast-close-button-start);
  right: var(--toast-close-button-end);
  top: 0;
  height: 20px;
  width: 20px;
  display: flex;
  justify-content: center;
  align-items: center;
  padding: 0;
  color: var(--normal-text);
  background: var(--normal-bg);
  border: 1px solid var(--normal-border);
  transform: var(--toast-close-button-transform);
  border-radius: 50%;
  cursor: pointer;
  z-index: 1;
  transition:
    opacity 100ms,
    background 200ms,
    border-color 200ms;
}
[data-sonner-toast][data-styled=true] [data-close-button]:focus-visible {
  box-shadow: 0px 4px 12px rgba(0, 0, 0, 0.1), 0 0 0 2px rgba(0, 0, 0, 0.2);
}
[data-sonner-toast][data-styled=true] [data-disabled=true] {
  cursor: not-allowed;
}
[data-sonner-toast][data-styled=true]:hover [data-close-button]:hover {
  background: var(--gray2);
  border-color: var(--gray5);
}
[data-sonner-toast][data-swiping=true]::before {
  content: "";
  position: absolute;
  left: -100%;
  right: -100%;
  height: 100%;
  z-index: -1;
}
[data-sonner-toast][data-y-position=top][data-swiping=true]::before {
  bottom: 50%;
  transform: scaleY(3) translateY(50%);
}
[data-sonner-toast][data-y-position=bottom][data-swiping=true]::before {
  top: 50%;
  transform: scaleY(3) translateY(-50%);
}
[data-sonner-toast][data-swiping=false][data-removed=true]::before {
  content: "";
  position: absolute;
  inset: 0;
  transform: scaleY(2);
}
[data-sonner-toast][data-expanded=true]::after {
  content: "";
  position: absolute;
  left: 0;
  height: calc(var(--gap) + 1px);
  bottom: 100%;
  width: 100%;
}
[data-sonner-toast][data-mounted=true] {
  --y: translateY(0);
  opacity: 1;
}
[data-sonner-toast][data-expanded=false][data-front=false] {
  --scale: var(--toasts-before) * 0.05 + 1;
  --y: translateY(calc(var(--lift-amount) * var(--toasts-before))) scale(calc(-1 * var(--scale)));
  height: var(--front-toast-height);
}
[data-sonner-toast] > * {
  transition: opacity 400ms;
}
[data-sonner-toast][data-x-position=right] {
  right: 0;
}
[data-sonner-toast][data-x-position=left] {
  left: 0;
}
[data-sonner-toast][data-expanded=false][data-front=false][data-styled=true] > * {
  opacity: 0;
}
[data-sonner-toast][data-visible=false] {
  opacity: 0;
  pointer-events: none;
}
[data-sonner-toast][data-mounted=true][data-expanded=true] {
  --y: translateY(calc(var(--lift) * var(--offset)));
  height: var(--initial-height);
}
[data-sonner-toast][data-removed=true][data-front=true][data-swipe-out=false] {
  --y: translateY(calc(var(--lift) * -100%));
  opacity: 0;
}
[data-sonner-toast][data-removed=true][data-front=false][data-swipe-out=false][data-expanded=true] {
  --y: translateY(calc(var(--lift) * var(--offset) + var(--lift) * -100%));
  opacity: 0;
}
[data-sonner-toast][data-removed=true][data-front=false][data-swipe-out=false][data-expanded=false] {
  --y: translateY(40%);
  opacity: 0;
  transition: transform 500ms, opacity 200ms;
}
[data-sonner-toast][data-removed=true][data-front=false]::before {
  height: calc(var(--initial-height) + 20%);
}
[data-sonner-toast][data-swiping=true] {
  transform: var(--y) translateY(var(--swipe-amount-y, 0px)) translateX(var(--swipe-amount-x, 0px));
  transition: none;
}
[data-sonner-toast][data-swiped=true] {
  -webkit-user-select: none;
  user-select: none;
}
[data-sonner-toast][data-swipe-out=true][data-y-position=bottom],
[data-sonner-toast][data-swipe-out=true][data-y-position=top] {
  animation-duration: 200ms;
  animation-timing-function: ease-out;
  animation-fill-mode: forwards;
}
[data-sonner-toast][data-swipe-out=true][data-swipe-direction=left] {
  animation-name: swipe-out-left;
}
[data-sonner-toast][data-swipe-out=true][data-swipe-direction=right] {
  animation-name: swipe-out-right;
}
[data-sonner-toast][data-swipe-out=true][data-swipe-direction=up] {
  animation-name: swipe-out-up;
}
[data-sonner-toast][data-swipe-out=true][data-swipe-direction=down] {
  animation-name: swipe-out-down;
}
@keyframes swipe-out-left {
  from {
    transform: var(--y) translateX(var(--swipe-amount-x));
    opacity: 1;
  }
  to {
    transform: var(--y) translateX(calc(var(--swipe-amount-x) - 100%));
    opacity: 0;
  }
}
@keyframes swipe-out-right {
  from {
    transform: var(--y) translateX(var(--swipe-amount-x));
    opacity: 1;
  }
  to {
    transform: var(--y) translateX(calc(var(--swipe-amount-x) + 100%));
    opacity: 0;
  }
}
@keyframes swipe-out-up {
  from {
    transform: var(--y) translateY(var(--swipe-amount-y));
    opacity: 1;
  }
  to {
    transform: var(--y) translateY(calc(var(--swipe-amount-y) - 100%));
    opacity: 0;
  }
}
@keyframes swipe-out-down {
  from {
    transform: var(--y) translateY(var(--swipe-amount-y));
    opacity: 1;
  }
  to {
    transform: var(--y) translateY(calc(var(--swipe-amount-y) + 100%));
    opacity: 0;
  }
}
@media (max-width: 600px) {
  [data-sonner-toaster] {
    position: fixed;
    right: var(--mobile-offset-right);
    left: var(--mobile-offset-left);
    width: 100%;
  }
  [data-sonner-toaster][dir=rtl] {
    left: calc(var(--mobile-offset-left) * -1);
  }
  [data-sonner-toaster] [data-sonner-toast] {
    left: 0;
    right: 0;
    width: calc(100% - var(--mobile-offset-left) * 2);
  }
  [data-sonner-toaster][data-x-position=left] {
    left: var(--mobile-offset-left);
  }
  [data-sonner-toaster][data-y-position=bottom] {
    bottom: var(--mobile-offset-bottom);
  }
  [data-sonner-toaster][data-y-position=top] {
    top: var(--mobile-offset-top);
  }
  [data-sonner-toaster][data-x-position=center] {
    left: var(--mobile-offset-left);
    right: var(--mobile-offset-right);
    transform: none;
  }
}
[data-sonner-toaster][data-sonner-theme=light] {
  --normal-bg: #fff;
  --normal-border: var(--gray4);
  --normal-text: var(--gray12);
  --success-bg: hsl(143, 85%, 96%);
  --success-border: hsl(145, 92%, 87%);
  --success-text: hsl(140, 100%, 27%);
  --info-bg: hsl(208, 100%, 97%);
  --info-border: hsl(221, 91%, 93%);
  --info-text: hsl(210, 92%, 45%);
  --warning-bg: hsl(49, 100%, 97%);
  --warning-border: hsl(49, 91%, 84%);
  --warning-text: hsl(31, 92%, 45%);
  --error-bg: hsl(359, 100%, 97%);
  --error-border: hsl(359, 100%, 94%);
  --error-text: hsl(360, 100%, 45%);
}
[data-sonner-toaster][data-sonner-theme=light] [data-sonner-toast][data-invert=true] {
  --normal-bg: #000;
  --normal-border: hsl(0, 0%, 20%);
  --normal-text: var(--gray1);
}
[data-sonner-toaster][data-sonner-theme=dark] [data-sonner-toast][data-invert=true] {
  --normal-bg: #fff;
  --normal-border: var(--gray3);
  --normal-text: var(--gray12);
}
[data-sonner-toaster][data-sonner-theme=dark] {
  --normal-bg: #000;
  --normal-bg-hover: hsl(0, 0%, 12%);
  --normal-border: hsl(0, 0%, 20%);
  --normal-border-hover: hsl(0, 0%, 25%);
  --normal-text: var(--gray1);
  --success-bg: hsl(150, 100%, 6%);
  --success-border: hsl(147, 100%, 12%);
  --success-text: hsl(150, 86%, 65%);
  --info-bg: hsl(215, 100%, 6%);
  --info-border: hsl(223, 43%, 17%);
  --info-text: hsl(216, 87%, 65%);
  --warning-bg: hsl(64, 100%, 6%);
  --warning-border: hsl(60, 100%, 9%);
  --warning-text: hsl(46, 87%, 65%);
  --error-bg: hsl(358, 76%, 10%);
  --error-border: hsl(357, 89%, 16%);
  --error-text: hsl(358, 100%, 81%);
}
[data-sonner-toaster][data-sonner-theme=dark] [data-sonner-toast] [data-close-button] {
  background: var(--normal-bg);
  border-color: var(--normal-border);
  color: var(--normal-text);
}
[data-sonner-toaster][data-sonner-theme=dark] [data-sonner-toast] [data-close-button]:hover {
  background: var(--normal-bg-hover);
  border-color: var(--normal-border-hover);
}
[data-rich-colors=true][data-sonner-toast][data-type=success] {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
}
[data-rich-colors=true][data-sonner-toast][data-type=success] [data-close-button] {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
}
[data-rich-colors=true][data-sonner-toast][data-type=info] {
  background: var(--info-bg);
  border-color: var(--info-border);
  color: var(--info-text);
}
[data-rich-colors=true][data-sonner-toast][data-type=info] [data-close-button] {
  background: var(--info-bg);
  border-color: var(--info-border);
  color: var(--info-text);
}
[data-rich-colors=true][data-sonner-toast][data-type=warning] {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}
[data-rich-colors=true][data-sonner-toast][data-type=warning] [data-close-button] {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}
[data-rich-colors=true][data-sonner-toast][data-type=error] {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}
[data-rich-colors=true][data-sonner-toast][data-type=error] [data-close-button] {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}
.sonner-loading-wrapper {
  --size: 16px;
  height: var(--size);
  width: var(--size);
  position: absolute;
  inset: 0;
  z-index: 10;
}
.sonner-loading-wrapper[data-visible=false] {
  transform-origin: center;
  animation: sonner-fade-out 0.2s ease forwards;
}
.sonner-spinner {
  position: relative;
  top: 50%;
  left: 50%;
  height: var(--size);
  width: var(--size);
}
.sonner-loading-bar {
  animation: sonner-spin 1.2s linear infinite;
  background: var(--gray11);
  border-radius: 6px;
  height: 8%;
  left: -10%;
  position: absolute;
  top: -3.9%;
  width: 24%;
}
.sonner-loading-bar:nth-child(1) {
  animation-delay: -1.2s;
  transform: rotate(0.0001deg) translate(146%);
}
.sonner-loading-bar:nth-child(2) {
  animation-delay: -1.1s;
  transform: rotate(30deg) translate(146%);
}
.sonner-loading-bar:nth-child(3) {
  animation-delay: -1s;
  transform: rotate(60deg) translate(146%);
}
.sonner-loading-bar:nth-child(4) {
  animation-delay: -0.9s;
  transform: rotate(90deg) translate(146%);
}
.sonner-loading-bar:nth-child(5) {
  animation-delay: -0.8s;
  transform: rotate(120deg) translate(146%);
}
.sonner-loading-bar:nth-child(6) {
  animation-delay: -0.7s;
  transform: rotate(150deg) translate(146%);
}
.sonner-loading-bar:nth-child(7) {
  animation-delay: -0.6s;
  transform: rotate(180deg) translate(146%);
}
.sonner-loading-bar:nth-child(8) {
  animation-delay: -0.5s;
  transform: rotate(210deg) translate(146%);
}
.sonner-loading-bar:nth-child(9) {
  animation-delay: -0.4s;
  transform: rotate(240deg) translate(146%);
}
.sonner-loading-bar:nth-child(10) {
  animation-delay: -0.3s;
  transform: rotate(270deg) translate(146%);
}
.sonner-loading-bar:nth-child(11) {
  animation-delay: -0.2s;
  transform: rotate(300deg) translate(146%);
}
.sonner-loading-bar:nth-child(12) {
  animation-delay: -0.1s;
  transform: rotate(330deg) translate(146%);
}
@keyframes sonner-fade-in {
  0% {
    opacity: 0;
    transform: scale(0.8);
  }
  100% {
    opacity: 1;
    transform: scale(1);
  }
}
@keyframes sonner-fade-out {
  0% {
    opacity: 1;
    transform: scale(1);
  }
  100% {
    opacity: 0;
    transform: scale(0.8);
  }
}
@keyframes sonner-spin {
  0% {
    opacity: 1;
  }
  100% {
    opacity: 0.15;
  }
}
@media (prefers-reduced-motion) {
  [data-sonner-toast],
  [data-sonner-toast] > *,
  .sonner-loading-bar {
    transition: none !important;
    animation: none !important;
  }
}
.sonner-loader {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  transform-origin: center;
  transition: opacity 200ms, transform 200ms;
}
.sonner-loader[data-visible=false] {
  opacity: 0;
  transform: scale(0.8) translate(-50%, -50%);
}
`);var qr=Array(12).fill(0);function Jr(e){return(()=>{var t=Ar(),n=t.firstChild;return M(n,g(v,{each:qr,children:(e,t)=>(()=>{var e=jr();return K(()=>E(e,`data-index`,t())),e})()})),K(n=>{var r=[`sonner-loading-wrapper`,e.class??e.className].filter(Boolean).join(` `),i=e.visible;return r!==n.e&&o(t,n.e=r),i!==n.t&&E(t,`data-visible`,n.t=i),n},{e:void 0,t:void 0}),t})()}function Yr(){return Mr()}function Xr(){return Nr()}function Zr(){return Pr()}function Qr(){return Fr()}function $r(e){switch(e){case`success`:return g(Yr,{});case`info`:return g(Zr,{});case`warning`:return g(Xr,{});case`error`:return g(Qr,{});default:return null}}function ei(){return Ir()}function ti(){let[e,t]=R(typeof document<`u`&&document.hidden);return Ae(()=>{let e=()=>{t(document.hidden)};document.addEventListener(`visibilitychange`,e),B(()=>{document.removeEventListener(`visibilitychange`,e)})}),e}var ni=1,ri=class{subscribers;toasts;dismissedToasts;constructor(){this.subscribers=[],this.toasts=[],this.dismissedToasts=new Set}subscribe=e=>(this.subscribers.push(e),()=>{let t=this.subscribers.indexOf(e);this.subscribers.splice(t,1)});publish=e=>{this.subscribers.forEach(t=>t(e))};addToast=e=>{this.publish(e),this.toasts=[...this.toasts,e]};create=e=>{let{message:t,...n}=e,r=typeof e.id==`string`&&e.id.length>0,i=typeof e.id==`number`||r?e.id:ni++,a=this.toasts.find(e=>e.id===i),o=e.dismissible===void 0||e.dismissible;return this.dismissedToasts.has(i)&&this.dismissedToasts.delete(i),a?this.toasts=this.toasts.map(n=>n.id===i?(this.publish({...n,...e,id:i,title:t,dismissible:o}),{...n,...e,id:i,dismissible:o,title:t}):n):this.addToast({title:t,...n,dismissible:o,id:i}),i};dismiss=e=>(e?(this.dismissedToasts.add(e),requestAnimationFrame(()=>{this.subscribers.forEach(t=>t({id:e,dismiss:!0}))})):this.toasts.forEach(e=>{this.dismissedToasts.add(e.id),this.subscribers.forEach(t=>t({id:e.id,dismiss:!0}))}),e);message=(e,t)=>this.create({...t,message:e});error=(e,t)=>this.create({...t,message:e,type:`error`});success=(e,t)=>this.create({...t,type:`success`,message:e});info=(e,t)=>this.create({...t,type:`info`,message:e});warning=(e,t)=>this.create({...t,type:`warning`,message:e});loading=(e,t)=>this.create({...t,type:`loading`,message:e});promise=(e,t)=>{if(!t)return;let n;t.loading!==void 0&&(n=this.create({...t,promise:e,type:`loading`,message:t.loading,description:typeof t.description==`function`?void 0:t.description}));let r=Promise.resolve(typeof e==`function`?e():e),i=n!==void 0,a,o=r.then(async e=>{if(a=[`resolve`,e],oi(e))i=!1,this.create({id:n,type:`default`,message:e});else if(ii(e)&&!e.ok){i=!1;let r=typeof t.error==`function`?await t.error(`HTTP error! status: ${e.status}`):t.error,a=typeof t.description==`function`?await t.description(`HTTP error! status: ${e.status}`):t.description,o=ai(r)?r:{message:r};this.create({id:n,type:`error`,description:a,...o})}else if(e instanceof Error){i=!1;let r=typeof t.error==`function`?await t.error(e):t.error,a=typeof t.description==`function`?await t.description(e):t.description,o=ai(r)?r:{message:r};this.create({id:n,type:`error`,description:a,...o})}else if(t.success!==void 0){i=!1;let r=typeof t.success==`function`?await t.success(e):t.success,a=typeof t.description==`function`?await t.description(e):t.description,o=ai(r)?r:{message:r};this.create({id:n,type:`success`,description:a,...o})}}).catch(async e=>{if(a=[`reject`,e],t.error!==void 0){i=!1;let r=typeof t.error==`function`?await t.error(e):t.error,a=typeof t.description==`function`?await t.description(e):t.description,o=ai(r)?r:{message:r};this.create({id:n,type:`error`,description:a,...o})}}).finally(()=>{i&&(this.dismiss(n),n=void 0),t.finally?.()}),s=()=>new Promise((e,t)=>{o.then(()=>{a[0]===`reject`?t(a[1]):e(a[1])}).catch(t)});return typeof n!=`string`&&typeof n!=`number`?{unwrap:s}:Object.assign(n,{unwrap:s})};custom=(e,t)=>{let n=t?.id||ni++;return this.create({jsx:e(n),...t,id:n}),n};getActiveToasts=()=>this.toasts.filter(e=>!this.dismissedToasts.has(e.id))};function ii(e){return e&&typeof e==`object`&&`ok`in e&&typeof e.ok==`boolean`&&`status`in e&&typeof e.status==`number`}function ai(e){return typeof e==`object`&&!!e&&`message`in e}function oi(e){return typeof Node<`u`&&e instanceof Node}var Q=new ri;function si(e,t){let n=t?.id||ni++;return Q.addToast({title:e,...t,id:n}),n}var ci=Object.assign(si,{success:Q.success,info:Q.info,warning:Q.warning,error:Q.error,custom:Q.custom,message:Q.message,promise:Q.promise,dismiss:Q.dismiss,loading:Q.loading},{getHistory:()=>Q.toasts,getToasts:()=>Q.getActiveToasts()});function li(e){return typeof e==`object`&&!!e&&`label`in e}var ui=3,di=`24px`,fi=`16px`,pi=4e3,mi=14,hi=45,gi=200;function _i(...e){return e.filter(Boolean).join(` `)}function vi(e){return typeof e==`function`?e():e}function yi(e){let[t,n]=e.split(`-`),r=[];return t&&r.push(t),n&&r.push(n),r}function bi(){if(typeof window>`u`||typeof document>`u`)return`ltr`;let e=document.documentElement.getAttribute(`dir`);return e===`auto`||!e?window.getComputedStyle(document.documentElement).direction:e}function xi(e,t){let n={};return[e,t].forEach((e,t)=>{let r=t===1,i=r?`--mobile-offset`:`--offset`,a=r?fi:di,o=e=>{for(let t of[`top`,`right`,`bottom`,`left`])n[`${i}-${t}`]=typeof e==`number`?`${e}px`:e};if(typeof e==`number`||typeof e==`string`)o(e);else if(typeof e==`object`&&e)for(let t of[`top`,`right`,`bottom`,`left`]){let r=e[t];n[`${i}-${t}`]=r===void 0?a:typeof r==`number`?`${r}px`:r}else o(a)}),n}function Si(e,t){return e??t}function Ci(e,t){return e??t??``}function wi(e,t){return e??t??``}function Ti(e){return e===`system`?typeof window<`u`&&window.matchMedia(`(prefers-color-scheme: dark)`).matches?`dark`:`light`:e}function Ei(e){let[n,r]=R(!1),[i,a]=R(!1),[s,c]=R(!1),[l,d]=R(!1),[f,p]=R(!1),[h,_]=R(null),[v,y]=R(null),[ee,x]=R(0),[S,C]=R(0),w,te=null,T=0,re=0,D=pi,[ie,O]=R(null),ae=()=>e.index===0,A=()=>e.index+1<=e.visibleToasts,j=()=>e.toast.type,N=()=>e.toast.dismissible!==!1,P=()=>Si(e.classNames,e.classes),oe=()=>wi(e.className,e.class),F=()=>Ci(e.descriptionClassName,e.descriptionClass),se=()=>wi(e.toast.className,e.toast.class),I=()=>Ci(e.toast.descriptionClassName,e.toast.descriptionClass),L=()=>Si(e.toast.classNames,e.toast.classes),ce=()=>e.toast.closeButton??e.closeButton,le=()=>e.toast.duration??e.duration??pi,ue=()=>e.toast.invert??e.invert,z=()=>j()===`loading`,de=()=>e.swipeDirections??yi(e.position),fe=b(()=>e.position.split(`-`)[0]),pe=b(()=>e.position.split(`-`)[1]),me=b(()=>Math.max(0,e.heights.findIndex(t=>t.toastId===e.toast.id))),he=b(()=>e.heights.reduce((e,t,n)=>n>=me()?e:e+t.height,0)),ge=b(()=>me()*(e.gap??mi)+he()),V=ti();m(()=>{D=le()});function H(){a(!0),x(ge()),e.setHeights(t=>t.filter(t=>t.toastId!==e.toast.id)),window.setTimeout(()=>{e.removeToast(e.toast)},gi)}function _e(){return e.icons?.loading?(()=>{var t=Lr();return M(t,()=>e.icons.loading),K(e=>{var n=_i(P()?.loader,L()?.loader,`sonner-loader`),r=j()===`loading`;return n!==e.e&&o(t,e.e=n),r!==e.t&&E(t,`data-visible`,e.t=r),e},{e:void 0,t:void 0}),t})():g(Jr,{get class(){return _i(P()?.loader,L()?.loader)},get visible(){return j()===`loading`}})}let ye=()=>e.toast.icon??e.icons?.[j()]??$r(j());return Ae(()=>{if(r(!0),!w)return;let t=w.getBoundingClientRect().height;C(t),e.setHeights(n=>[{toastId:e.toast.id,toasterId:e.toast.toasterId,height:t,position:e.toast.position},...n]),B(()=>{e.setHeights(t=>t.filter(t=>t.toastId!==e.toast.id))})}),m(()=>{if(!n()||!w)return;vi(e.toast.title),vi(e.toast.description);let t=w.style.height;w.style.height=`auto`;let r=w.getBoundingClientRect().height;w.style.height=t,C(r),e.setHeights(t=>t.find(t=>t.toastId===e.toast.id)?t.map(t=>t.toastId===e.toast.id?{...t,height:r}:t):[{toastId:e.toast.id,toasterId:e.toast.toasterId,height:r,position:e.toast.position},...t])}),m(t(()=>[e.expanded,e.interacting,e.toast,j(),V(),le()],([t,n,r,i])=>{if(r.promise&&i===`loading`||r.duration===1/0||i===`loading`)return;let a;t||n||(e.pauseWhenPageIsHidden??!0)&&V()?(()=>{if(re<T){let e=new Date().getTime()-T;D-=e}re=new Date().getTime()})():D!==1/0&&(T=new Date().getTime(),a=setTimeout(()=>{r.onAutoClose?.(r),H()},D)),B(()=>{a&&clearTimeout(a)})})),m(t(()=>e.toast.delete,t=>{t&&(H(),e.toast.onDismiss?.(e.toast))})),(()=>{var t=Vr(),r=t.firstChild,a=r.firstChild;t.$$pointermove=e=>{if(!ie()||!N()||(window.getSelection()?.toString().length??0)>0)return;let t=e.clientY-ie().y,n=e.clientX-ie().x;!h()&&(Math.abs(n)>1||Math.abs(t)>1)&&_(Math.abs(n)>Math.abs(t)?`x`:`y`);let r={x:0,y:0},i=e=>1/(1.5+Math.abs(e)/20);h()===`y`?(de().includes(`top`)||de().includes(`bottom`))&&(r.y=de().includes(`top`)&&t<0||de().includes(`bottom`)&&t>0?t:t*i(t)):h()===`x`&&(de().includes(`left`)||de().includes(`right`))&&(r.x=de().includes(`left`)&&n<0||de().includes(`right`)&&n>0?n:n*i(n)),(Math.abs(r.x)>0||Math.abs(r.y)>0)&&p(!0),w?.style.setProperty(`--swipe-amount-x`,`${r.x}px`),w?.style.setProperty(`--swipe-amount-y`,`${r.y}px`)},t.$$pointerup=()=>{if(l()||!N())return;O(null);let t=Number(w?.style.getPropertyValue(`--swipe-amount-x`).replace(`px`,``)||0),n=Number(w?.style.getPropertyValue(`--swipe-amount-y`).replace(`px`,``)||0),r=Math.max(1,new Date().getTime()-(te?.getTime()??0)),i=h()===`x`?t:n,a=Math.abs(i)/r;Math.abs(i)>=hi||a>.11?(x(ge()),e.toast.onDismiss?.(e.toast),h()===`x`?y(t>0?`right`:`left`):y(n>0?`down`:`up`),H(),d(!0)):(w?.style.setProperty(`--swipe-amount-x`,`0px`),w?.style.setProperty(`--swipe-amount-y`,`0px`),p(!1),c(!1),_(null))},t.$$pointerdown=e=>{e.button!==2&&!z()&&N()&&(e.target.closest(`button`)||(te=new Date,x(ge()),e.currentTarget.setPointerCapture(e.pointerId),c(!0),O({x:e.clientX,y:e.clientY})))},t.addEventListener(`dragend`,()=>{c(!1),_(null),O(null)});var m=w;return typeof m==`function`?ne(m,t):w=t,M(t,g(k,{get when(){return u(()=>!(!ce()||e.toast.jsx))()&&j()!==`loading`},get children(){var t=Rr();return t.$$click=()=>{!z()&&N()&&(H(),e.toast.onDismiss?.(e.toast))},t.$$pointerup=e=>e.stopPropagation(),t.$$pointerdown=e=>e.stopPropagation(),M(t,()=>e.icons?.close??g(ei,{})),K(n=>{var r=e.closeButtonAriaLabel??`Close toast`,i=z(),a=_i(P()?.closeButton,L()?.closeButton);return r!==n.e&&E(t,`aria-label`,n.e=r),i!==n.t&&E(t,`data-disabled`,n.t=i),a!==n.a&&o(t,n.a=a),n},{e:void 0,t:void 0,a:void 0}),t}}),r),M(t,g(k,{get when(){return u(()=>!!((j()||e.toast.icon||e.toast.promise)&&e.toast.icon!==null))()&&(e.icons?.[j()]!==null||e.toast.icon)},get children(){var t=zr();return M(t,(()=>{var t=u(()=>!!(e.toast.promise||e.toast.type===`loading`&&!e.toast.icon));return()=>t()?e.toast.icon||_e():null})(),null),M(t,(()=>{var t=u(()=>e.toast.type!==`loading`);return()=>t()?ye():null})(),null),K(()=>o(t,_i(P()?.icon,L()?.icon))),t}}),r),M(a,(()=>{var t=u(()=>!!e.toast.jsx);return()=>t()?e.toast.jsx:vi(e.toast.title)})()),M(r,g(k,{get when(){return e.toast.description},get children(){var t=Br();return M(t,()=>vi(e.toast.description)),K(()=>o(t,_i(F(),I(),P()?.description,L()?.description))),t}}),null),M(t,g(k,{get when(){return e.toast.cancel},children:t=>g(k,{get when(){return!li(t())},get fallback(){return(()=>{var n=Hr();return n.$$click=e=>{let n=t();N()&&(n.onClick?.(e),H())},M(n,()=>t().label),K(t=>{var r=e.toast.cancelButtonStyle??e.cancelButtonStyle,i=_i(P()?.cancelButton,L()?.cancelButton);return t.e=ve(n,r,t.e),i!==t.t&&o(n,t.t=i),t},{e:void 0,t:void 0}),n})()},get children(){return t()}})}),null),M(t,g(k,{get when(){return e.toast.action},children:t=>g(k,{get when(){return!li(t())},get fallback(){return(()=>{var n=Ur();return n.$$click=e=>{t().onClick?.(e),!e.defaultPrevented&&H()},M(n,()=>t().label),K(t=>{var r=e.toast.actionButtonStyle??e.actionButtonStyle,i=_i(P()?.actionButton,L()?.actionButton);return t.e=ve(n,r,t.e),i!==t.t&&o(n,t.t=i),t},{e:void 0,t:void 0}),n})()},get children(){return t()}})}),null),K(c=>{var u=_i(oe(),se(),P()?.toast,L()?.toast,P()?.default,P()?.[j()],L()?.[j()]),d=e.toast.richColors??e.defaultRichColors,p=!(e.toast.jsx||e.toast.unstyled||e.unstyled),m=n(),h=!!e.toast.promise,g=f(),_=i(),y=A(),b=fe(),x=pe(),C=e.index,w=ae(),te=s(),ne=N(),T=j(),re=ue(),D=l(),ie=v(),O=!!(e.expanded||e.expandByDefault&&n()),k=e.toast.testId,M={"--index":e.index,"--toasts-before":e.index,"--z-index":e.toasts.length-e.index,"--offset":`${i()?ee():ge()}px`,"--initial-height":e.expandByDefault?`auto`:`${S()}px`,...e.style,...e.toast.style},F=_i(P()?.content,L()?.content),I=_i(P()?.title,L()?.title);return u!==c.e&&o(t,c.e=u),d!==c.t&&E(t,`data-rich-colors`,c.t=d),p!==c.a&&E(t,`data-styled`,c.a=p),m!==c.o&&E(t,`data-mounted`,c.o=m),h!==c.i&&E(t,`data-promise`,c.i=h),g!==c.n&&E(t,`data-swiped`,c.n=g),_!==c.s&&E(t,`data-removed`,c.s=_),y!==c.h&&E(t,`data-visible`,c.h=y),b!==c.r&&E(t,`data-y-position`,c.r=b),x!==c.d&&E(t,`data-x-position`,c.d=x),C!==c.l&&E(t,`data-index`,c.l=C),w!==c.u&&E(t,`data-front`,c.u=w),te!==c.c&&E(t,`data-swiping`,c.c=te),ne!==c.w&&E(t,`data-dismissible`,c.w=ne),T!==c.m&&E(t,`data-type`,c.m=T),re!==c.f&&E(t,`data-invert`,c.f=re),D!==c.y&&E(t,`data-swipe-out`,c.y=D),ie!==c.g&&E(t,`data-swipe-direction`,c.g=ie),O!==c.p&&E(t,`data-expanded`,c.p=O),k!==c.b&&E(t,`data-testid`,c.b=k),c.T=ve(t,M,c.T),F!==c.A&&o(r,c.A=F),I!==c.O&&o(a,c.O=I),c},{e:void 0,t:void 0,a:void 0,o:void 0,i:void 0,n:void 0,s:void 0,h:void 0,r:void 0,d:void 0,l:void 0,u:void 0,c:void 0,w:void 0,m:void 0,f:void 0,y:void 0,g:void 0,p:void 0,b:void 0,T:void 0,A:void 0,O:void 0}),t})()}function Di(e){let t=O({position:`bottom-right`,hotkey:[`altKey`,`KeyT`],theme:`light`,gap:mi,visibleToasts:ui,dir:bi(),containerAriaLabel:`Notifications`},e),n=Ti(t.theme),[r,i]=bn({toasts:[]}),a=b(()=>{let e=r.toasts;return t.id?e.filter(e=>e.toasterId===t.id):e.filter(e=>!e.toasterId)}),s=b(()=>Array.from(new Set([t.position,...a().filter(e=>e.position).map(e=>e.position)]))),[c,l]=R([]),[u,d]=R(!1),[f,p]=R(!1),[h,_]=R(n),[y,ee]=R(null),[x,S]=R(!1),C,w=()=>t.hotkey.join(`+`).replace(/Key/g,``).replace(/Digit/g,``),te=()=>wi(t.className,t.class),T=()=>t.toastOptions,re=()=>Si(T()?.classNames,T()?.classes),D=()=>Ci(T()?.descriptionClassName,T()?.descriptionClass),ie=()=>wi(T()?.className,T()?.class),ae=e=>{i(`toasts`,t=>(t.find(t=>t.id===e.id)?.delete||Q.dismiss(e.id),t.filter(({id:t})=>t!==e.id)))};return Ae(()=>{let e=Q.subscribe(e=>{if(e.dismiss){requestAnimationFrame(()=>{i(`toasts`,Dn(t=>{t.forEach(t=>{t.id===e.id&&(t.delete=!0)})}))});return}let t=e,n=r.toasts.findIndex(e=>e.id===t.id);n===-1?i(`toasts`,Dn(e=>{e.unshift(t)})):i(`toasts`,n,wn(t))});B(e)}),m(()=>{let e=t.theme;if(e!==`system`){_(e);return}if(typeof window>`u`)return;let n=window.matchMedia(`(prefers-color-scheme: dark)`),r=({matches:e})=>{_(e?`dark`:`light`)};r(n);try{n.addEventListener(`change`,r),B(()=>n.removeEventListener(`change`,r))}catch{n.addListener(r),B(()=>n.removeListener(r))}}),m(()=>{a().length<=1&&d(!1)}),Ae(()=>{let e=e=>{t.hotkey.length>0&&t.hotkey.every(t=>e[t]||e.code===t)&&(d(!0),C?.focus()),e.code===`Escape`&&(document.activeElement===C||C?.contains(document.activeElement))&&d(!1)};document.addEventListener(`keydown`,e),B(()=>document.removeEventListener(`keydown`,e))}),B(()=>{y()&&(y()?.focus({preventScroll:!0}),ee(null),S(!1))}),(()=>{var e=Wr();return M(e,g(v,{get each(){return s()},children:(e,n)=>{let[r,i]=e.split(`-`),s=b(()=>a().filter(t=>!t.position&&n()===0||t.position===e)),m=b(()=>c().filter(t=>n()===0&&!t.position||t.position===e));return g(k,{get when(){return a().length>0},get children(){var n=Gr();n.$$pointerup=()=>p(!1),n.$$pointerdown=e=>{e.target instanceof HTMLElement&&e.target.dataset.dismissible===`false`||p(!0)},n.addEventListener(`dragend`,()=>d(!1)),n.addEventListener(`mouseleave`,()=>{f()||d(!1)}),n.$$mousemove=()=>d(!0),n.addEventListener(`mouseenter`,()=>d(!0)),n.addEventListener(`focus`,e=>{e.target instanceof HTMLElement&&e.target.dataset.dismissible===`false`||x()||(S(!0),ee(e.relatedTarget))}),n.addEventListener(`blur`,e=>{x()&&!e.currentTarget.contains(e.relatedTarget)&&(S(!1),y()&&(y()?.focus({preventScroll:!0}),ee(null)))});var a=C;return typeof a==`function`?ne(a,n):C=n,E(n,`data-y-position`,r),E(n,`data-x-position`,i),M(n,g(v,{get each(){return s()},children:(n,r)=>g(Ei,{get icons(){return t.icons},get index(){return r()},toast:n,get defaultRichColors(){return t.richColors},get duration(){return T()?.duration??t.duration},get class(){return ie()},get descriptionClassName(){return D()},get invert(){return!!t.invert},get visibleToasts(){return t.visibleToasts},get closeButton(){return T()?.closeButton??t.closeButton??!1},get interacting(){return f()},position:e,get style(){return T()?.style},get unstyled(){return T()?.unstyled},get classNames(){return re()},get cancelButtonStyle(){return T()?.cancelButtonStyle},get actionButtonStyle(){return T()?.actionButtonStyle},get closeButtonAriaLabel(){return T()?.closeButtonAriaLabel},removeToast:ae,get toasts(){return s()},get heights(){return m()},setHeights:l,get expandByDefault(){return!!t.expand},get gap(){return t.gap},get expanded(){return u()},get swipeDirections(){return t.swipeDirections},get pauseWhenPageIsHidden(){return t.pauseWhenPageIsHidden}})})),K(e=>{var r=t.dir===`auto`?bi():t.dir,i=te(),a=h(),s={"--front-toast-height":`${m()[0]?.height??0}px`,"--gap":`${t.gap}px`,...t.style,...xi(t.offset,t.mobileOffset)};return r!==e.e&&E(n,`dir`,e.e=r),i!==e.t&&o(n,e.t=i),a!==e.a&&E(n,`data-sonner-theme`,e.a=a),e.o=ve(n,s,e.o),e},{e:void 0,t:void 0,a:void 0,o:void 0}),n}})}})),K(()=>E(e,`aria-label`,t.customAriaLabel??`${t.containerAriaLabel} ${w()}`)),e})()}Le([`pointerdown`,`pointerup`,`pointermove`,`click`,`mousemove`]);var Oi=2e3;function ki(e){return!e.description||e.description.length<=2e3?e:{...e,description:`${e.description.slice(0,Oi)}…`}}function Ai(){return{nextId:0,entries:[]}}function ji(e,t){if(t.type===`custom.shown`)return{state:{...e,nextId:e.nextId-1},effects:[]};if(t.type===`toast.released`)return{state:Ni(e,t.id),effects:[]};if(t.type===`toast.dismissed`)return{state:t.id===void 0?{nextId:e.nextId,entries:[]}:Ni(e,t.id),effects:[{type:`sonner.dismiss`,id:t.id}]};let n=e.entries.filter(e=>t.liveIds.has(e.id)),r=n.find(e=>e.key===t.key);if(r&&r.id===t.topmostLiveId)return{state:{nextId:e.nextId,entries:n.map(e=>e===r?{...e,options:t.options}:e)},id:r.id,effects:[{type:`sonner.publish`,id:r.id,options:t.options},{type:`dom.pulse`,id:r.id}]};let i=e.nextId-1;return{state:{nextId:i,entries:[...r?n.filter(e=>e!==r):n,{id:i,key:t.key,options:t.options}]},id:i,effects:[...r?[{type:`sonner.dismiss`,id:r.id}]:[],{type:`sonner.publish`,id:i,options:t.options}]}}function Mi(e,t){return e.entries.find(e=>e.id===t)?.options}function Ni(e,t){return e.entries.some(e=>e.id===t)?{nextId:e.nextId,entries:e.entries.filter(e=>e.id!==t)}:e}var Pi=w(`<div data-slot=toast-v2-icon>`),Fi=w(`<div data-slot=toast-v2-content>`),Ii=w(`<div data-slot=toast-v2-title>`),Li=w(`<div data-slot=toast-v2-description>`),Ri=w(`<div data-slot=toast-v2-actions>`),zi=w(`<button type=button data-slot=toast-v2-close-button>`),Bi=w(`<svg width=16 height=16 viewBox="0 0 16 16"fill=none xmlns=http://www.w3.org/2000/svg aria-hidden=true><path d="M4.25 11.75L11.75 4.25"stroke=currentColor></path><path d="M11.75 11.75L4.25 4.25"stroke=currentColor>`),Vi=w(`<button type=button data-component=button-v2 data-size=small>`);function Hi(t){let n=Re(),[r,i]=G(t,[`class`,`className`,`style`,`toastOptions`,`swipeDirections`]);return g(A,{ref:e=>{e.setAttribute(`data-kb-top-layer`,``),e.setAttribute(`data-focus-scope`,``);let t=()=>{e.querySelectorAll(`.toast-v2-region .toast-v2`).forEach(e=>{let t=e.dataset.visible===`false`;e.toggleAttribute(`data-floating-overlay`,!t||e.dataset.removed===`true`),e.inert=t,e.tabIndex=t?-1:0})},n=new MutationObserver(t);n.observe(e,{subtree:!0,childList:!0,attributes:!0,attributeFilter:[`data-visible`,`data-removed`]}),t(),B(()=>n.disconnect())},get children(){return g(Di,O({get position(){return e(n.locale())?`bottom-left`:`bottom-right`},get offset(){return e(n.locale())?{left:32,bottom:48}:{right:32,bottom:48}},mobileOffset:16,gap:12,duration:5e3,swipeDirections:[`bottom`],get className(){return[`toast-v2-region`,r.className,r.class].filter(Boolean).join(` `)},get style(){return{"--width":`320px`,...r.style}},get toastOptions(){return{...r.toastOptions,unstyled:!0,closeButton:!0,closeButtonAriaLabel:r.toastOptions?.closeButtonAriaLabel??n.t(`ui.common.dismiss`)}}},i))}})}var Ui=I();function Wi(e){return g(Ui.Provider,{get value(){return e.toastId},get children(){return e.children}})}function Gi(e){return(()=>{var t=Pi();return r(t,e,!1,!1),t})()}function Ki(e){return(()=>{var t=Fi();return r(t,e,!1,!1),t})()}function qi(e){return(()=>{var t=Ii();return r(t,e,!1,!1),t})()}function Ji(e){return(()=>{var t=Li();return r(t,e,!1,!1),t})()}function Yi(e){return(()=>{var t=Ri();return r(t,e,!1,!1),t})()}function Xi(e){let t=Re(),n=V(Ui),[i,a]=G(e,[`children`,`onClick`]);return(()=>{var e=zi();return r(e,O({get"aria-label"(){return t.t(`ui.common.dismiss`)}},a,{onClick:e=>{i.onClick instanceof Function&&i.onClick(e),!e.defaultPrevented&&n!==void 0&&$i.dismiss(n)}}),!1,!0),M(e,()=>i.children??g(Zi,{})),e})()}function Zi(){return Bi()}var Qi=Object.assign(Wi,{Region:Hi,Icon:Gi,Content:Ki,Title:qi,Description:Ji,Actions:Yi,CloseButton:Xi}),$i={show(e,t){ta({type:`custom.shown`});let n=ea.nextId;return ci.custom(t=>e({toastId:Number(t)}),{id:n,className:`toast-v2`,duration:t?.persistent?1/0:t?.duration,unstyled:!0,description:t?.resize?()=>{t.resize?.()}:void 0}),n},dismiss(e){return ta({type:`toast.dismissed`,id:e}),e}},ea=Ai();function ta(e){na(ji(ea,e))}function na(e){return ea=e.state,e.effects.forEach(e=>{if(e.type===`sonner.publish`)return ia(e.id,e.options);if(e.type===`sonner.dismiss`)return ci.dismiss(e.id);oa(e.id)}),e}function ra(e){let t=ki(typeof e==`string`?{description:e}:e),n=JSON.stringify({title:t.title,description:t.description,variant:t.variant,duration:t.duration,persistent:t.persistent,actions:t.actions?.map(e=>[e.label,e.variant])}),r=ci.getToasts();return na(ji(ea,{type:`toast.shown`,key:n,options:t,liveIds:new Set(r.map(e=>e.id)),topmostLiveId:r.at(-1)?.id})).id}function ia(e,t){let n=()=>void ta({type:`toast.released`,id:e});ci.message(t.title??``,{id:e,description:t.description,icon:t.icon,action:aa(e,t.actions),closeButton:!0,duration:t.persistent?1/0:t.duration,className:`toast-v2 toast-v2--${t.variant??`default`}`,testId:`toast-v2-${e}`,unstyled:!0,onDismiss:()=>{let t=Mi(ea,e);n(),t?.onDismiss?.()},onAutoClose:n})}function aa(e,t){if(t?.length)return g(Qi.Actions,{get children(){return t.map((t,n)=>(()=>{var r=Vi();return r.$$click=()=>{let t=Mi(ea,e);if(!t)return;let r=t.actions?.[n]?.onClick;r&&r!==`dismiss`&&r(),$i.dismiss(e)},M(r,()=>t.label),K(e=>{var n=t.variant===`secondary`?`ghost`:`neutral`,i=t.variant??`primary`;return n!==e.e&&E(r,`data-variant`,e.e=n),i!==e.t&&E(r,`data-action-variant`,e.t=i),e},{e:void 0,t:void 0}),r})())}})}function oa(e){typeof document<`u`&&typeof requestAnimationFrame<`u`&&requestAnimationFrame(()=>{let t=document.querySelector(`[data-testid="toast-v2-${e}"]`);t&&!Be()&&t.animate([{scale:1},{scale:1.025},{scale:1}],{duration:160,easing:`ease-out`})})}Le([`click`]);var sa=w(`<span class=advanced-hint>Relay address, pairing code, diagnostics`),ca=w(`<div class="settings-list advanced-body"><p class=row-desc></p><div class=actions></div><p class=advanced-id>Extension ID <code>`),la=w(`<main class=settings><section class=status-card aria-live=polite><div class=status-line><span class=dot aria-hidden=true></span><div class=status-text><h1 class=status-title></h1></div></div></section><section class=settings-section><h2 class=settings-section-title><button type=button class=advanced-toggle><span class=advanced-title>Advanced</span><span class=advanced-chevron></span></button></h2></section><footer class=settings-foot>Agents open their own tabs. To share one of yours, click the browse button on it. The debugging bar's button (Cancel or OK) disconnects browse from every tab; click the browse button on a tab to lend it again.`),ua=w(`<a class=link>Setup guide`),da=w(`<p class=status-sub>`),fa=w(`<div class=status-update><p class=status-sub>. Run this in a terminal, or ask your agent to update browse:`),pa=w(`<p class=advanced-status><span class=dot aria-hidden=true></span><span>`),ma=w(`<section class=settings-section><h2 class=settings-section-title></h2><div class=settings-list>`),ha=w(`<div class=row><div class=row-text><span class=row-label></span></div><div class=row-control>`),ga=w(`<span class=row-desc>`),_a=w(`<span class=row-fixed tabindex=0>`),va=w(`<code>`),ya=e=>e.charAt(0).toUpperCase()+e.slice(1);function ba(){let e=fe(),t=e.state,[n,r]=U(Qe,Xe),[i,a]=U(tt,Ze),[o,s]=U(rt,et),[c,l]=U(Je,We),[d,f]=U(Ye,st),[p,m]=U(it,ct),[h,_]=U(nt,qe),[v,y]=U($e,He),[ee,b]=U(ot,He),[S]=U(Ke,e=>typeof e==`string`?e:``),C=e=>{let t=e.trim().slice(0,60);t!==S()&&(t?chrome.storage.local.set({[Ke]:t}):chrome.storage.local.remove(Ke))},w=()=>e.send({type:`agents.reconnect`}),te=()=>Da(t()),[T,re]=R(!1),D,ie=()=>{re(!0),requestAnimationFrame(()=>D.scrollIntoView({block:`nearest`,behavior:`smooth`}))},O=()=>void chrome.runtime.sendMessage({action:at}).then(e=>navigator.clipboard.writeText(e?.text??`No diagnostics.`)).then(()=>ra({title:`Diagnostics copied`,description:`Paste them into a bug report.`,variant:`success`}));return(()=>{var A=la(),j=A.firstChild,N=j.firstChild,P=N.firstChild.nextSibling,oe=P.firstChild,F=j.nextSibling,se=F.firstChild.firstChild,I=se.firstChild.nextSibling;F.nextSibling,M(A,g(xe,{get end(){return(()=>{var e=ua();return K(()=>E(e,`href`,chrome.runtime.getURL(`onboarding.html`))),e})()}}),j),M(oe,()=>Ta(t())),M(P,g(k,{get when(){return Ea(t())},children:e=>(()=>{var t=da();return M(t,g(z,{get text(){return e()}})),t})()}),null),M(N,g(k,{get when(){return te()},children:e=>g(x,{variant:`neutral`,get icon(){return e()===`reconnect`?`refresh`:void 0},get onClick(){return e()===`pair`?ie:w},get children(){return e()===`pair`?`Pair with a code`:`Reconnect`}})}),null),M(j,g(k,{get when(){return lt(t()?.autoUpdate)},children:e=>g(ge,{tone:`warn`,get children(){return g(z,{get text(){return pe(e())}})}})}),null),M(j,g(k,{get when(){return t()?.update},children:e=>(()=>{var t=fa(),n=t.firstChild,r=n.firstChild;return M(n,()=>ya(e().summary),r),M(t,g(Ee,{get text(){return e().command}}),null),t})()}),null),M(A,g(wa,{title:`This browser`,get children(){return g($,{label:`Name for agents`,description:`When several browsers connect to one relay, agents pick one by this name. Leave it empty to use the default.`,get children(){return g(Pe,{get value(){return S()},onBlur:e=>C(e.currentTarget.value),onKeyDown:e=>{e.key===`Enter`&&e.currentTarget.blur()},maxlength:60,get placeholder(){return t()?.browser?.name??`Browser and computer`},"aria-label":`Name for agents`,autocomplete:`off`,spellcheck:!1})}})}}),F),M(A,g(wa,{title:`Agent tabs`,get children(){return[g($,{label:`Open agent tabs in a separate window`,description:`Off: they open in the background of the window you're using.`,get fixedBy(){return t()?.overrides?.agentWindow&&`OPENCODE_BROWSER_AGENT_WINDOW`},get children(){return g(kr,{hideLabel:!0,get disabled(){return t()?.overrides?.agentWindow!==void 0},get checked(){return(t()?.overrides?.agentWindow??n())===`separate`},onChange:e=>r(e?`separate`:`current`),children:`Open agent tabs in a separate window`})}}),g($,{label:`Group agent tabs`,description:`Keeps the tabs agents open together in a tab group.`,get children(){return g(Ca,{options:xa,get value(){return i()},onChange:e=>a(e)})}}),g($,{label:`Collapse agent tab groups`,description:`Folds agent tab groups away while you're on one of your own tabs.`,get children(){return g(kr,{hideLabel:!0,get checked(){return o()===`auto`},onChange:e=>s(e?`auto`:`off`),children:`Collapse agent tab groups`})}}),g($,{label:`Close idle agent tabs`,description:`A tab stays open while a script or recording runs in it, or while it waits for you.`,get children(){return g(Ca,{options:Sa,get value(){return String(c())},onChange:e=>l(Number(e))})}}),g($,{label:`Mute agent tabs`,description:`Nothing plays from a tab an agent opened.`,get children(){return g(kr,{hideLabel:!0,get checked(){return d()===`on`},onChange:e=>f(e?`on`:`off`),children:`Mute agent tabs`})}})]}}),F),M(A,g(wa,{title:`Agent input`,get children(){return g($,{label:`Human-like input`,description:`Curved mouse paths, paced typing and scrolling. Off is faster, but easier for sites to flag as a bot.`,get fixedBy(){return t()?.overrides?.humanInput&&`OPENCODE_BROWSER_HUMAN_INPUT`},get children(){return g(kr,{hideLabel:!0,get disabled(){return t()?.overrides?.humanInput!==void 0},get checked(){return(t()?.overrides?.humanInput??p())===`on`},onChange:e=>m(e?`on`:`off`),children:`Human-like input`})}})}}),F),M(A,g(wa,{title:`Handoffs`,get children(){return g($,{label:`Notify me on every handoff`,description:`A system notification as well as the card on the page. Off: only on recorded tabs, where there's no card.`,get children(){return g(kr,{hideLabel:!0,get checked(){return h()===`always`},onChange:e=>_(e?`always`:`recording`),children:`Notify me on every handoff`})}})}}),F),M(A,g(wa,{title:`Labs`,get children(){return[g($,{label:`Save pages as PDF`,description:`Experimental. Lets agents save a tab as a PDF file, laid out as the browser prints it. Restart your agent after turning it on.`,get children(){return g(kr,{hideLabel:!0,get checked(){return v()===`on`},onChange:e=>y(e?`on`:`off`),children:`Save pages as PDF`})}}),g($,{label:`Name this browser after its profile`,description:`Experimental. When “Name for agents” is empty and the relay runs on this computer, agents see this browser by its profile, like Chrome – Work, instead of Chrome on your computer. Its id changes once.`,get children(){return g(kr,{hideLabel:!0,get checked(){return ee()===`on`},onChange:e=>b(e?`on`:`off`),children:`Name this browser after its profile`})}})]}}),F),M(A,g(k,{get when(){return u(()=>!!Ue(t()?.autoUpdate))()&&t()?.autoUpdate},children:t=>g(wa,{title:`Updates`,get children(){return g($,{label:`Automatic updates`,get description(){return[Oa(t()),`Off: browse tells you here when a new version is out.`].filter(Boolean).join(` `)},get fixedBy(){return t().overriddenBy},get children(){return g(kr,{hideLabel:!0,get disabled(){return t().overriddenBy!==void 0},get checked(){return(t().overriddenBy?t().effective:t().mode)===`on`},onChange:t=>e.send({type:`autoUpdate.set`,mode:t?`on`:`notify`}),children:`Automatic updates`})}})}})}),F);var L=D;return typeof L==`function`?ne(L,F):D=F,se.$$click=()=>re(!T()),M(se,g(k,{get when(){return!T()},get children(){return sa()}}),I),M(I,g(ae,{get name(){return T()?`outline-chevron-down`:`outline-chevron-right`}})),M(F,g(k,{get when(){return T()},get children(){var n=ca(),r=n.firstChild,i=r.nextSibling,a=i.nextSibling.firstChild.nextSibling;return M(n,g(k,{get when(){return t()},children:e=>(()=>{var n=pa(),r=n.firstChild.nextSibling;return M(r,g(z,{get text(){return he(e(),chrome.runtime.id===Ge)}})),K(()=>E(n,`data-state`,t()?.status)),n})()}),r),M(n,g(ke,{relay:e}),r),M(r,g(z,{text:"The relay runs on this computer unless your agent runs on another one: run `browse set hostname 0.0.0.0` there, then enter that computer's Tailscale IP or name. A pairing code is only needed for a new relay, or after this browser was unpaired: run `browse pair` on the relay's computer. It works once, within 10 minutes."})),M(i,g(x,{variant:`neutral`,icon:`refresh`,onClick:w,children:`Reconnect`}),null),M(i,g(x,{variant:`neutral`,onClick:()=>{e.send({type:`tabs.cleanup`}),ra({title:`Agent tabs closed`,variant:`success`})},children:`Close agent tabs`}),null),M(i,g(x,{variant:`neutral`,icon:`copy`,onClick:O,children:`Copy diagnostics`}),null),M(a,()=>chrome.runtime.id),n}}),null),M(A,g(Qi.Region,{}),null),K(e=>{var n=t()?.status??`connecting`,r=T();return n!==e.e&&E(j,`data-state`,e.e=n),r!==e.t&&E(se,`aria-expanded`,e.t=r),e},{e:void 0,t:void 0}),A})()}var xa=[{value:`shared`,label:`One group for all agents`},{value:`session`,label:`One group per task`},{value:`none`,label:`Don't group`}],Sa=[{value:`10`,label:`After 10 minutes`},{value:`30`,label:`After 30 minutes`},{value:`60`,label:`After 1 hour`},{value:`0`,label:`Never`}];function Ca(e){return g(_r,{get options(){return e.options},get current(){return e.options.find(t=>t.value===e.value)},value:e=>e.value,label:e=>e.label,placement:`bottom-end`,gutter:6,onSelect:t=>t&&e.onChange(t.value)})}function wa(e){return(()=>{var t=ma(),n=t.firstChild,r=n.nextSibling;return M(n,()=>e.title),M(r,()=>e.children),t})()}function $(e){return(()=>{var t=ha(),n=t.firstChild,r=n.firstChild,i=n.nextSibling;return M(r,()=>e.label),M(n,g(k,{get when(){return e.description},children:e=>(()=>{var t=ga();return M(t,g(z,{get text(){return e()}})),t})()}),null),M(i,g(k,{get when(){return e.fixedBy},children:e=>g(Me,{placement:`top`,get value(){return[`Set by `,(()=>{var t=va();return M(t,e),t})(),` on the relay. Unset it there to change this here.`]},get children(){var t=_a();return M(t,g(ae,{name:`info`})),K(()=>E(t,`aria-label`,`Set by ${e()} on the relay`)),t}})}),null),M(i,()=>e.children,null),t})()}function Ta(e){if(e===void 0)return`Connecting to the relay…`;let t=e.relay.remote?e.relay.address:void 0;switch(e.status){case`connected`:return t?`Connected to the relay at ${t}`:`Connected to the relay on this computer`;case`connecting`:return`Connecting to the relay…`;case`conflict`:return`Another browser is using the relay`;case`incompatible`:return`This extension and the relay don't match`;case`unpaired`:return`Not paired with the relay`;case`untrusted`:return`The relay didn't accept this browser`;default:return t?`Waiting for the relay at ${t}`:`Waiting for an agent`}}function Ea(e){if(e===void 0)return;let t=e.relay.remote?e.relay.address:void 0;switch(e.status){case`connected`:return e.browser?`\`${e.browser.id}\` is how agents call this browser.`:`No agent is using a tab yet.`;case`offline`:return t?`It starts the first time an agent there uses the browse tools.`:`The relay starts the first time an agent uses the browse tools.`;case`conflict`:return`Close browse in the other browser or profile, then reconnect.`;case`incompatible`:return`Update this extension and the browse CLI on this computer.`;case`unpaired`:return`Until it's paired, no agent can use this browser.`;case`untrusted`:return"Enter a new code from `browse pair` on the relay's computer.";default:return}}var Da=e=>e?.status===`unpaired`||e?.status===`untrusted`?`pair`:e?.status===`conflict`||e?.status===`incompatible`?`reconnect`:void 0;function Oa(e){return[e.version?`Installed: ${e.version}${e.channel===`dev`?` (dev channel)`:``}.`:``,e.pending?`${e.pending} is ready and switches in once no agent is using the browser.`:``,!e.pending&&e.latest&&e.latest!==e.version?`Newest: ${e.latest}.`:``,e.checkFailed?`Last update check failed: ${e.checkFailed.replace(/[.!?]+$/,``)}.`:``].filter(Boolean).join(` `)}Se(),c(()=>g(ba,{}),document.getElementById(`root`)),Le([`click`]);