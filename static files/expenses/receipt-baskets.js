(() => {
 function syncRecipients(card){
  const matched=Boolean(card.querySelector('select[name$="-item"]')?.value);
  const controls=card.querySelector('[data-unmatched-recipients]');
  if(controls)controls.hidden=matched;
  card.querySelectorAll('input[name$=recipients]').forEach(input=>{input.disabled=matched;if(matched)input.checked=false});
 }
 document.querySelectorAll('.receipt-review-line').forEach(syncRecipients);
 document.addEventListener('change',event=>{
  const card=event.target.closest('.receipt-review-line');if(!card)return;
  if(event.target.matches('select[name$="-item"]') && event.target.value){
   card.querySelectorAll('input[name$=recipients]').forEach(input=>input.checked=false);
   card.querySelector('select[name$="-destination"]').value='';
  }
  if(event.target.matches('select[name$="-destination"]') && event.target.value)card.querySelector('select[name$="-item"]').value='';
  if(event.target.matches('input[name$=recipients]') && event.target.checked)card.querySelector('select[name$="-item"]').value='';
  syncRecipients(card);
 },true);
 const studio=document.querySelector('.unmatched-studio');if(!studio)return;
 const cards=[...studio.querySelectorAll('[data-unmatched]')], targets=[...studio.querySelectorAll('[data-basket]')],status=studio.querySelector('[data-basket-status]');let selected=null;
 if(!cards.length){studio.hidden=true;return;}
 function choose(card){selected=card;cards.forEach(c=>c.classList.toggle('basket-selected',c===card));status.textContent='Choose a basket for '+card.querySelector('h2').textContent+'.';}
 function refresh(){
  studio.querySelectorAll('[data-basket-chips]').forEach(el=>el.replaceChildren());
  cards.forEach(card=>{
   const picked=[...card.querySelectorAll('input[name$=recipients]:checked')];
   const names=picked.map(input=>input.closest('label').textContent.trim());
   card.querySelector('[data-basket-assignment]').textContent=names.length?'🧺 '+names.join(' + '):'Not assigned yet';card.classList.toggle('basket-assigned',names.length>0);card.hidden=names.length>0;
   picked.forEach(input=>{const area=studio.querySelector(`[data-basket-chips="${input.value}"]`);if(area){const chip=document.createElement('span');chip.textContent=card.querySelector('h2').textContent.replace(/^Receipt \d+ · /,'');chip.tabIndex=0;chip.setAttribute('role','button');chip.setAttribute('aria-label','Review or reassign '+chip.textContent);
    function reopen(){card.hidden=false;choose(card);card.querySelector('details').open=true;card.scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',block:'center'});}
    chip.addEventListener('click',event=>{event.stopPropagation();reopen();});chip.addEventListener('keydown',event=>{if(['Enter',' '].includes(event.key)){event.preventDefault();event.stopPropagation();reopen();}});area.append(chip);}});
  });
 }
 function place(target){
  if(!selected){status.textContent='Tap an unmatched item first, then choose its basket.';return;}
  const card=selected,id=target.dataset.basket;
  card.querySelector('select[name$="-item"]').value='';
  syncRecipients(card);
  card.querySelectorAll('input[name$=recipients]').forEach(input=>input.checked=id==='all'||input.value===id);
  card.classList.remove('basket-landed');void card.offsetWidth;card.classList.add('basket-landed');
  card.dispatchEvent(new Event('change',{bubbles:true}));refresh();status.textContent=cards.every(c=>c.hidden)?'All unmatched items are in baskets. Tap an item in a basket to review it.':'Item moved to its basket. Choose the next unmatched item.';selected=null;cards.forEach(c=>c.classList.remove('basket-selected'));
 }
 cards.forEach(card=>{
  card.addEventListener('click',event=>{if(!event.target.closest('input,select,summary,textarea,label'))choose(card);});
  card.addEventListener('keydown',event=>{if(event.target===card && ['Enter',' '].includes(event.key)){event.preventDefault();choose(card);}});
  // Touch gestures start on the handle so the rest of the page still scrolls.
  const handle=card.querySelector('[data-basket-drag]');
  let touchDrag=null;
  function finishTouch(event,cancelled=false){
   if(!touchDrag || event.pointerId!==touchDrag.id)return;
   const target=document.elementFromPoint(event.clientX,event.clientY)?.closest('[data-basket]');
   touchDrag.preview.remove();touchDrag=null;
   targets.forEach(t=>t.classList.remove('basket-hover'));
   if(!cancelled && targets.includes(target))place(target);
   else status.textContent='Item not moved. Slide it onto a basket, or tap a basket.';
  }
  handle?.addEventListener('pointerdown',event=>{
   if(event.pointerType==='mouse')return;
   event.preventDefault();choose(card);
   const preview=document.createElement('div');preview.className='receipt-drag-preview';
   preview.textContent=card.querySelector('h2').textContent;
   preview.style.left=(event.clientX+12)+'px';preview.style.top=(event.clientY+12)+'px';
   document.body.append(preview);touchDrag={id:event.pointerId,preview};
   handle.setPointerCapture(event.pointerId);
  });
  handle?.addEventListener('pointermove',event=>{
   if(!touchDrag || event.pointerId!==touchDrag.id)return;
   touchDrag.preview.style.left=(event.clientX+12)+'px';touchDrag.preview.style.top=(event.clientY+12)+'px';
   const target=document.elementFromPoint(event.clientX,event.clientY)?.closest('[data-basket]');
   targets.forEach(t=>t.classList.toggle('basket-hover',t===target));
  });
  handle?.addEventListener('pointerup',event=>finishTouch(event));
  handle?.addEventListener('pointercancel',event=>finishTouch(event,true));
  handle?.addEventListener('lostpointercapture',event=>finishTouch(event,true));
  let dragPreview;
  card.addEventListener('dragstart',event=>{
   if(event.target.closest('input,select,textarea,summary,label')){event.preventDefault();return}
   window.getSelection()?.removeAllRanges();
   choose(card);
   dragPreview?.remove();
   dragPreview=document.createElement('div');
   dragPreview.className='receipt-drag-preview';
   dragPreview.textContent=card.querySelector('h2').textContent;
   document.body.append(dragPreview);
   event.dataTransfer.setData('text/plain',dragPreview.textContent);
   event.dataTransfer.effectAllowed='move';
   event.dataTransfer.setDragImage(dragPreview,20,20);
  });
  card.addEventListener('dragend',()=>{
   dragPreview?.remove();dragPreview=null;
   selected=null;cards.forEach(c=>c.classList.remove('basket-selected'));
   targets.forEach(target=>target.classList.remove('basket-hover'));
  });
  card.addEventListener('change',()=>{const chosen=card.querySelectorAll('input[name$=recipients]:checked');if(chosen.length)card.querySelector('select[name$="-item"]').value='';refresh();});
 });
 targets.forEach(target=>{target.addEventListener('click',()=>place(target));target.addEventListener('dragover',event=>{event.preventDefault();target.classList.add('basket-hover');});target.addEventListener('dragleave',()=>target.classList.remove('basket-hover'));target.addEventListener('drop',event=>{event.preventDefault();target.classList.remove('basket-hover');place(target);});});refresh();
})();
