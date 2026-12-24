(() => {
  "use strict";
  // A native dialog provides focus containment, focus restoration and top-layer
  // isolation; the existing selects and their listeners remain the source of truth.
  const more=document.querySelector(".exec-more");
  const sheet=more.querySelector("dialog");
  const trigger=more.querySelector("summary");
  const close=()=>{if(sheet.open)sheet.close();more.open=false;};
  trigger.addEventListener("click",event=>{
    event.preventDefault();
    if(sheet.open){close();return;}
    more.open=true;sheet.showModal();sheet.querySelector(".sheet-close").focus();
  });
  sheet.querySelector(".sheet-close").addEventListener("click",close);
  sheet.querySelector(".sheet-apply").addEventListener("click",close);
  sheet.addEventListener("close",()=>{more.open=false;if(!more.closest("main").hidden)trigger.focus({preventScroll:true});});
  sheet.addEventListener("click",event=>{if(event.target===sheet){const r=sheet.getBoundingClientRect();if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom)close();}});
  more.addEventListener("toggle",()=>{if(!more.open&&sheet.open)sheet.close();});
  const detail=document.getElementById("detail");
  let opener;
  document.addEventListener("click",e=>{const b=e.target.closest("[data-section]");if(b)opener=b;},true);
  detail.addEventListener("close",()=>opener?.focus({preventScroll:true}));
})();
