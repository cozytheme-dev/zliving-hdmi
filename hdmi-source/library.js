(() => {
  if (location.origin !== 'http://127.0.0.1:20123' || !location.pathname.startsWith('/home/video/')) return;
  let box = document.getElementById('living-room');
  const queue = [document.querySelector('#app')?.__vue__].filter(Boolean);
  let info, detail;
  for (const vm of queue) {
    if (typeof vm.play === "function" && vm.videoInfo?.video_list?.length && vm.$el?.offsetWidth) {
      // The HDMI range tabs handle TV focus but not mouse clicks.
      if (vm.$refs?.xScrollContent_collection && typeof vm.changeEpisodeLimit === 'function') {
        for (const group of vm.episodeFilterArr || []) {
          const tab = document.getElementById(group.name);
          if (!tab || !vm.$el.contains(tab) || tab.tvRangeBound) continue;
          tab.tvRangeBound = true;
          tab.style.cursor = 'pointer';
          tab.addEventListener('click', () => {
            const range = vm.episodeFilterArr.find(item => item.name === tab.id);
            if (!range) return;
            vm.showMore = true;
            vm.changeEpisodeLimit(range);
          });
        }
      }
      info = vm.videoInfo;
      detail = vm;
      break;
    }
    queue.push(...vm.$children);
  }
  if (!info) {
    box?.dispose();
    return;
  }
  const list = info.video_list;
  if (box && (box.items !== list || box.vm !== detail)) {
    box.dispose();
    box = null;
  }
  if (!box) {
    box = document.createElement('div');
    box.id = 'living-room';
    box.items = list;
    box.vm = detail;
    box.style.cssText = 'position:fixed;z-index:2147483646;pointer-events:none;display:none;font:500 23px/1.45 sans-serif;color:white;background:rgba(15,18,26,.94);padding:9px 16px;border-radius:7px;white-space:nowrap;box-shadow:0 3px 16px #0006';
    document.body.append(box);
    const root = detail.$el;
    const original = detail.play;
    const hide = () => {box.style.display='none';};
    const hover = event => {
      hide();
      const tab = event.target.closest('.item[id],.focus-item[id],.anotherTvList .videoItem');
      if (!tab || !root.contains(tab)) return;
      const item = tab.id ? list.find(v=>String(v.video_id)===tab.id) :
        detail.episodeLimitArr?.[Array.from(root.querySelectorAll('.anotherTvList .videoItem')).indexOf(tab)];
      if (!item) return;
      const text = [item.episode_name,item.episode_overview,item.episode_desc,item.overview,item.ep,item.file_name]
        .find(s=>typeof s==='string' && s.trim());
      if (!text) return;
      const chars = Array.from(text.trim().replace(/\s+/g,' '));
      box.textContent = chars.slice(0,12).join('')+(chars.length>12?'…':'');
      box.style.display='block';
      const r = tab.getBoundingClientRect();
      box.style.left = Math.max(10,Math.min(innerWidth-box.offsetWidth-10,(r.left+r.right-box.offsetWidth)/2))+'px';
      box.style.top = (r.top>box.offsetHeight+14?r.top-box.offsetHeight-10:r.bottom+10)+'px';
    };
    root.addEventListener('mouseover',hover);
    root.addEventListener('mouseout',hide);
    root.addEventListener('click',hide,true);
    window.addEventListener('scroll',hide,true);

    const key = 'tv-resume:'+JSON.stringify([detail.username,detail.classification_id,detail.id || list[0].video_id]);
    const history = () => JSON.stringify([info.history?.video_id,info.history?.play_duration]);
    const useProgress = (item,sec) => {
      detail.lastPlay = {...item,index:list.indexOf(item)+1,play_file_path:item.file_path,play_duration:sec};
    };
    try {
      const saved = JSON.parse(localStorage.getItem(key));
      const match = list.find(v=>v.video_id!=null && v.video_id===saved?.id);
      if (match && saved.base===history() && Number.isSafeInteger(saved.sec)) useProgress(match,saved.sec);
    } catch {}
    let fallback;
    function play(items,title,resume,target) {
      const native = () => original.call(detail,items,title,resume,target);
      const event = window.event;
      if (!event?.isTrusted || event.type!=='click' || !root.contains(event.target) ||
          detail.plat==='shareClass' || window.__extDevMap?.[detail.classification_id]) return native();
      const selected = target==='lastpaly' ? detail.lastPlay : target==='firstplay' ? items[0] : target;
      const item = list.find(v=>v===selected || (selected?.video_id!=null && v.video_id===selected.video_id));
      if (!item?.file_name || !item.file_path || item.encrypted_path) return native();
      if (fallback) return;
      const sec = resume ? Math.floor(Number(selected.play_duration)||0) : 0;
      if (sec<0 || sec>604800) return native();
      fallback = native;
      box.request = [item.file_name,item.file_path,info.title||item.file_name,sec];
    }
    detail.play = play;
    box.finish = (ok,progress) => {
      const retry=fallback;
      fallback=null;
      if (!root.isConnected || detail.videoInfo?.video_list!==list) return;
      if (!ok) return retry?.();
      if (!progress) return;
      const match=list.filter(v=>v.file_name===progress[0]);
      if (match.length!==1) return;
      const item=match[0], sec=progress[1];
      useProgress(item,sec);
      try { localStorage.setItem(key,JSON.stringify({id:item.video_id,sec,base:history()})); } catch {}
    };
    box.dispose = () => {
      if (detail.play===play) detail.play=original;
      root.removeEventListener('mouseover',hover);
      root.removeEventListener('mouseout',hide);
      root.removeEventListener('click',hide,true);
      window.removeEventListener('scroll',hide,true);
      box.remove();
    };
  }
  const request=box.request;
  delete box.request;
  return request;
})()
