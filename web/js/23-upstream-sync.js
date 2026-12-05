// 23-upstream-sync：9-3 父 mod 更新检查与三方合并工作台面板
(function(){
  const _us = {
    items: [],
    stats: {},
    selectedRel: '',
    detail: null,
    tab: 'merge',
    busy: false,
    seq: 0,
    editorDirty: false,
  };

  function _el(id){ return document.getElementById(id); }

  function _setBadge(stats){
    const btn = _el('upstreamSyncBtn');
    const badge = _el('upstreamSyncBadge');
    if(!btn || !badge) return;
    const n = Number((stats && stats.actionable) || 0);
    const c = Number((stats && stats.conflict) || 0);
    if(n > 0){
      badge.textContent = String(n);
      badge.style.display = 'inline-block';
      badge.classList.toggle('danger', c > 0);
      btn.classList.add('has-updates');
    }else{
      badge.textContent = '0';
      badge.style.display = 'none';
      badge.classList.remove('danger');
      btn.classList.remove('has-updates');
    }
  }

  async function refreshUpstreamSyncBadge(){
    try{
      if(typeof DATA === 'undefined' || !DATA || !Array.isArray(DATA.roots) || DATA.roots.length === 0){
        _setBadge({actionable: 0, conflict: 0});
        return;
      }
      const r = await fetch('/api/upstream_sync?status=actionable&limit=1', {cache: 'no-store'});
      if(!r.ok) return;
      const j = await r.json();
      if(j && j.ok) _setBadge(j.stats || {});
    }catch(_e){}
  }

  function _renderDiffHtml(diffText){
    if(!diffText) return '<span class="us-d-meta">（无差异内容）</span>';
    return diffText.split('\n').map(function(line){
      const esc = escapeHtml(line);
      if(line.startsWith('+++') || line.startsWith('---')){
        return '<span class="us-d-meta">' + esc + '</span>';
      }
      if(line.startsWith('@@')){
        return '<span class="us-d-hunk">' + esc + '</span>';
      }
      if(line.startsWith('+')){
        return '<span class="us-d-add">' + esc + '</span>';
      }
      if(line.startsWith('-')){
        return '<span class="us-d-del">' + esc + '</span>';
      }
      return esc;
    }).join('\n');
  }

  function _renderObjSummary(summary){
    const box = _el('usObjSummary');
    if(!box) return;
    if(!summary){
      box.style.display = 'none';
      box.innerHTML = '';
      return;
    }
    const chips = [];
    (summary.added || []).slice(0, 12).forEach(function(id){
      chips.push('<span class="us-obj-chip add">+' + escapeHtml(id) + '</span>');
    });
    (summary.modified || []).slice(0, 12).forEach(function(id){
      chips.push('<span class="us-obj-chip mod">~' + escapeHtml(id) + '</span>');
    });
    (summary.removed || []).slice(0, 12).forEach(function(id){
      chips.push('<span class="us-obj-chip del">-' + escapeHtml(id) + '</span>');
    });
    const head = '<span class="us-note">父层对象变动（' + escapeHtml(summary.cat) +
      '）：新增 ' + Number(summary.added_count || 0) +
      ' · 修改 ' + Number(summary.modified_count || 0) +
      ' · 删除 ' + Number(summary.removed_count || 0) + '</span>';
    box.innerHTML = head + (chips.length ? ' ' + chips.join(' ') : '');
    box.style.display = 'flex';
  }

  function _domainActionForRel(rel){
    const low = (rel || '').toLowerCase();
    if(low.startsWith('common/national_focus/')){
      return {label: '打开国策画布', run: function(){ closeUpstreamSync(); }};
    }
    if(low.startsWith('events/')){
      return {label: '打开事件编辑器', run: function(){
        closeUpstreamSync();
        if(typeof openEvents === 'function') openEvents();
      }};
    }
    if(low.startsWith('common/ideas/')){
      return {label: '打开国家精神编辑器', run: function(){
        closeUpstreamSync();
        const el = _el('ideaEntry');
        if(el) el.click();
      }};
    }
    if(low.startsWith('common/technologies/')){
      return {label: '打开科技编辑器', run: function(){
        closeUpstreamSync();
        if(typeof openTech === 'function') openTech();
      }};
    }
    if(low.startsWith('history/states/')){
      return {label: '打开州 / 地块', run: function(){
        closeUpstreamSync();
        const el = _el('stateEntry');
        if(el) el.click();
      }};
    }
    if(low.startsWith('history/countries/')){
      return {label: '打开国家中心', run: function(){
        closeUpstreamSync();
        const el = _el('countryEntry');
        if(el) el.click();
      }};
    }
    if(low.startsWith('map/')){
      return {label: '打开地图编辑器', run: function(){
        closeUpstreamSync();
        const el = _el('mapEntry');
        if(el) el.click();
      }};
    }
    return null;
  }

  function _setActiveTab(tab){
    _us.tab = tab;
    const item = _us.detail;
    const tabMap = {
      parent: _el('usTabParent'),
      mine: _el('usTabMine'),
      merge: _el('usTabMerge'),
      diff2: _el('usTabDiff2'),
    };
    Object.keys(tabMap).forEach(function(k){
      if(tabMap[k]) tabMap[k].classList.toggle('primary', k === tab);
    });

    const diffEl = _el('usDiffView');
    const mergeBox = _el('usMergeBox');
    const binBox = _el('usBinaryBox');
    if(!item || !diffEl || !mergeBox || !binBox) return;

    if(!item.is_text){
      diffEl.style.display = 'none';
      mergeBox.style.display = 'none';
      binBox.style.display = 'block';
      binBox.className = 'us-banner warn';
      binBox.textContent = '二进制或超大文件（' + (item.rel || '') + '）不支持文本三方合并；可选择「采用父层最新」或「保留我的并更新基线」。';
      return;
    }

    binBox.style.display = 'none';
    if(tab === 'merge'){
      diffEl.style.display = 'none';
      mergeBox.style.display = 'flex';
      return;
    }

    mergeBox.style.display = 'none';
    diffEl.style.display = 'block';
    let txt = '';
    if(tab === 'parent') txt = item.diff_base_to_parent || '';
    else if(tab === 'mine') txt = item.diff_base_to_mine || '';
    else if(tab === 'diff2') txt = item.diff_mine_to_parent || '';
    diffEl.innerHTML = _renderDiffHtml(txt);
  }

  function _updateConflictUi(){
    const item = _us.detail;
    const banner = _el('usConflictBanner');
    const tools = _el('usConflictTools');
    const ed = _el('usMergeEditor');
    if(!banner || !tools || !ed || !item) return;

    const m = item.merge;
    if(!m){
      banner.className = 'us-banner warn';
      banner.textContent = item.status === 'no_base'
        ? '历史覆写文件缺少接管基线，仅提供直接对比，可通过下方按钮将当前父层登记为基线。'
        : '暂无三方合并预览（仅单侧或已同步）。';
      tools.style.display = 'none';
      return;
    }
    const hasMarkers = /^<<<<<<<\s/m.test(ed.value || '') || /^>>>>>>>\s/m.test(ed.value || '');
    if(hasMarkers){
      banner.className = 'us-banner warn';
      banner.textContent = '检测到未解决的冲突块（可用下方快捷裁决按钮，或手动修改并删除 <<<<<<< / ||||||| / ======= / >>>>>>> 标记后保存）。';
      tools.style.display = 'flex';
    }else if(m.has_conflicts){
      banner.className = 'us-banner ok';
      banner.textContent = '冲突标记已清理，请核对内容后点击「保存已解决合并」。';
      tools.style.display = 'none';
    }else{
      banner.className = 'us-banner ok';
      banner.textContent = '双方修改无重叠冲突，可直接点击「应用三方合并」（自动校验花括号配平与 BOM 编码）。';
      tools.style.display = 'none';
    }
  }

  function _resolveConflicts(side){
    const ed = _el('usMergeEditor');
    if(!ed) return;
    const pat = /^<<<<<<<[^\n]*\r?\n([\s\S]*?)^\|\|\|\|\|\|\|[^\n]*\r?\n[\s\S]*?^=======\r?\n([\s\S]*?)^>>>>>>>[^\n]*(?:\r?\n)?/gm;
    ed.value = (ed.value || '').replace(pat, function(_m, mineBlk, parentBlk){
      return side === 'mine' ? mineBlk : parentBlk;
    });
    _us.editorDirty = true;
    _updateConflictUi();
  }

  function _renderActionButtons(){
    const item = _us.detail;
    const bMerge = _el('usBtnApplyMerge');
    const bParent = _el('usBtnTakeParent');
    const bKeep = _el('usBtnKeepMine');
    const bDom = _el('usBtnOpenDomain');
    if(!bMerge || !bParent || !bKeep || !bDom) return;

    if(!item || _us.busy){
      bMerge.disabled = true;
      bParent.disabled = true;
      bKeep.disabled = true;
      bDom.disabled = true;
      return;
    }

    const canMerge = Boolean(item.is_text && item.status !== 'parent_removed' && item.merge);
    bMerge.disabled = !canMerge;
    bMerge.textContent = item.status === 'conflict' ? '保存已解决合并' : '应用三方合并';

    bParent.disabled = (item.status === 'parent_removed');

    bKeep.disabled = false;
    if(item.status === 'parent_removed') bKeep.textContent = '转为独立文件（清除基线）';
    else if(item.status === 'no_base') bKeep.textContent = '以父层登记基线';
    else bKeep.textContent = '保留我的并更新基线';

    const dom = _domainActionForRel(item.rel);
    if(dom){
      bDom.disabled = false;
      bDom.textContent = dom.label;
      bDom.onclick = dom.run;
    }else{
      bDom.disabled = true;
      bDom.textContent = '请在对应模块或文件系统编辑';
      bDom.onclick = null;
    }
  }

  function _renderDetail(item){
    _us.detail = item;
    _us.editorDirty = false;
    const empty = _el('usEmptyHint');
    const inner = _el('usDetailInner');
    if(!item){
      if(empty) empty.style.display = 'block';
      if(inner) inner.style.display = 'none';
      return;
    }
    if(empty) empty.style.display = 'none';
    if(inner) inner.style.display = 'flex';

    const metaEl = _el('usDetailMeta');
    if(metaEl){
      const baseVer = item.source_version ? (' v' + item.source_version) : '';
      const parVer = item.parent_version ? (' v' + item.parent_version) : '';
      const layerInfo = item.parent_layer
        ? ('基线：' + escapeHtml(item.source_layer || '未知') + escapeHtml(baseVer) +
           ' → 当前父层：' + escapeHtml(item.parent_layer) + escapeHtml(parVer))
        : ('原基线：' + escapeHtml(item.source_layer || '未知') + escapeHtml(baseVer));
      metaEl.innerHTML =
        '<code>' + escapeHtml(item.rel) + '</code>' +
        '<span class="us-st ' + escapeHtml(item.status) + '">' + escapeHtml(item.status_label || item.status) + '</span>' +
        '<span>' + layerInfo + '</span>' +
        (item.reason ? '<span style="color:var(--accent)">' + escapeHtml(item.reason) + '</span>' : '');
    }

    _renderObjSummary(item.object_summary);

    const ed = _el('usMergeEditor');
    if(ed){
      ed.value = (item.merge && typeof item.merge.merged_text === 'string') ? item.merge.merged_text : '';
    }
    _updateConflictUi();

    const tParent = _el('usTabParent');
    const tMine = _el('usTabMine');
    const tMerge = _el('usTabMerge');
    if(tParent) tParent.disabled = !item.is_text || !item.has_snapshot || item.status === 'parent_removed';
    if(tMine) tMine.disabled = !item.is_text || !item.has_snapshot;
    if(tMerge) tMerge.disabled = !item.is_text || !item.merge;

    let defaultTab = 'parent';
    if(!item.is_text) defaultTab = 'diff2';
    else if(item.status === 'conflict' || item.status === 'auto_mergeable') defaultTab = 'merge';
    else if(item.status === 'no_base') defaultTab = 'diff2';
    else if(item.status === 'parent_removed') defaultTab = item.has_snapshot ? 'mine' : 'diff2';
    _setActiveTab(defaultTab);
    _renderActionButtons();
  }

  async function loadUpstreamDetail(rel){
    const seq = ++_us.seq;
    _us.selectedRel = rel;
    document.querySelectorAll('#usList .us-item').forEach(function(el){
      el.classList.toggle('on', el.dataset.rel === rel);
    });
    try{
      const r = await fetch('/api/upstream_sync/detail?file=' + encodeURIComponent(rel), {cache: 'no-store'});
      const j = await r.json();
      if(seq !== _us.seq) return;
      if(!j || !j.ok){
        status((j && j.msg) || '读取文件对比失败', true);
        return;
      }
      _renderDetail(j.item);
    }catch(e){
      if(seq !== _us.seq) return;
      status('读取文件对比失败：' + (e && e.message ? e.message : e), true);
    }
  }

  function _populateDirOptions(items){
    const sel = _el('usDir');
    if(!sel) return;
    const prev = sel.value || '';
    const dirs = new Set();
    (items || []).forEach(function(it){
      const parts = (it.rel || '').split('/');
      if(parts.length >= 2) dirs.add(parts[0]);
      if(parts.length >= 3) dirs.add(parts[0] + '/' + parts[1]);
    });
    const sorted = Array.from(dirs).sort();
    sel.innerHTML = '<option value="">全部目录</option>' + sorted.map(function(d){
      return '<option value="' + escapeHtml(d) + '">' + escapeHtml(d) + '</option>';
    }).join('');
    if(prev && sorted.includes(prev)) sel.value = prev;
  }

  async function loadUpstreamList(){
    const stSel = _el('usStatus');
    const dirSel = _el('usDir');
    const qEl = _el('usQuery');
    const statusFilter = stSel ? stSel.value : 'actionable';
    const dirFilter = dirSel ? dirSel.value : '';
    const q = qEl ? qEl.value.trim() : '';

    const sumEl = _el('usSummary');
    if(sumEl) sumEl.textContent = '扫描中…';

    try{
      const qs = new URLSearchParams({
        status: statusFilter,
        dir: dirFilter,
        q: q,
        limit: '300',
      });
      const r = await fetch('/api/upstream_sync?' + qs.toString(), {cache: 'no-store'});
      const j = await r.json();
      if(!j || !j.ok){
        if(sumEl) sumEl.textContent = '无法扫描';
        const empty = _el('usEmptyHint');
        if(empty) empty.textContent = (j && j.msg) || '请先加载可写的 submod';
        _renderDetail(null);
        return;
      }

      _us.items = j.items || [];
      _us.stats = j.stats || {};
      _setBadge(_us.stats);

      if(sumEl){
        const act = Number(_us.stats.actionable || 0);
        sumEl.textContent = act > 0 ? ('待处理 ' + act + ' 项') : '全部已同步';
      }
      const statEl = _el('usStat');
      if(statEl){
        const st = _us.stats;
        statEl.textContent =
          '共扫描 ' + Number(st.total || 0) + ' 个文件：' +
          '冲突 ' + Number(st.conflict || 0) +
          ' · 可自动合并 ' + Number(st.auto_mergeable || 0) +
          ' · 仅父变 ' + Number(st.parent_only || 0) +
          ' · 父删 ' + Number(st.parent_removed || 0) +
          ' · 无基线 ' + Number(st.no_base || 0) +
          ' · 已同步 ' + Number(st.clean || 0);
      }

      if(!dirFilter) _populateDirOptions(_us.items);

      const listEl = _el('usList');
      if(!listEl) return;
      if(_us.items.length === 0){
        listEl.innerHTML = '<div class="us-empty">当前筛选条件下没有需要处理的上游更新</div>';
        const empty = _el('usEmptyHint');
        if(empty) empty.textContent = '当前没有待处理的父 mod 更新文件';
        _renderDetail(null);
        return;
      }

      listEl.innerHTML = _us.items.map(function(it){
        const on = it.rel === _us.selectedRel ? ' on' : '';
        const srcText = it.parent_layer
          ? (it.parent_layer + (it.parent_version ? ' v' + it.parent_version : ''))
          : '父层已删除';
        return '<button class="us-item' + on + '" data-rel="' + escapeHtml(it.rel) + '">' +
          '<div class="us-item-top">' +
            '<span class="us-st ' + escapeHtml(it.status) + '">' + escapeHtml(it.status_label || it.status) + '</span>' +
            '<span class="us-item-sub">' + escapeHtml(srcText) + '</span>' +
          '</div>' +
          '<div class="us-item-path">' + escapeHtml(it.rel) + '</div>' +
          (it.reason ? '<div class="us-item-sub">' + escapeHtml(it.reason) + '</div>' : '') +
        '</button>';
      }).join('');

      listEl.querySelectorAll('.us-item').forEach(function(btn){
        btn.onclick = function(){ loadUpstreamDetail(btn.dataset.rel); };
      });

      const keep = _us.items.find(function(x){ return x.rel === _us.selectedRel; });
      const targetRel = keep ? keep.rel : _us.items[0].rel;
      await loadUpstreamDetail(targetRel);
    }catch(e){
      if(sumEl) sumEl.textContent = '扫描失败';
      status('扫描父 mod 更新失败：' + (e && e.message ? e.message : e), true);
    }
  }

  async function applyUpstreamAction(action){
    const item = _us.detail;
    if(!item || _us.busy) return;
    _us.busy = true;
    _renderActionButtons();
    try{
      const payload = {file: item.rel, action: action};
      if(action === 'apply_merge'){
        const ed = _el('usMergeEditor');
        if(ed && (item.status === 'conflict' || _us.editorDirty)){
          payload.custom_text = ed.value;
        }
      }
      const r = await fetch('/api/upstream_sync/apply', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      });
      const j = await r.json();
      if(!j || !j.ok){
        status((j && j.msg) || '操作未成功', true);
        return;
      }
      status(j.msg || '已完成');
      if(j.need_reload && typeof loadData === 'function'){
        await loadData();
      }
      await loadUpstreamList();
      await refreshUpstreamSyncBadge();
    }catch(e){
      status('操作失败：' + (e && e.message ? e.message : e), true);
    }finally{
      _us.busy = false;
      _renderActionButtons();
    }
  }

  function openUpstreamSync(){
    const m = _el('upstreamSyncModal');
    if(!m) return;
    m.classList.add('show');
    loadUpstreamList();
  }

  function closeUpstreamSync(){
    const m = _el('upstreamSyncModal');
    if(m) m.classList.remove('show');
  }

  function _bind(){
    const btn = _el('upstreamSyncBtn');
    const modal = _el('upstreamSyncModal');
    if(btn) btn.onclick = openUpstreamSync;
    const closeBtn = _el('usClose');
    if(closeBtn) closeBtn.onclick = closeUpstreamSync;
    const refBtn = _el('usRefresh');
    if(refBtn) refBtn.onclick = loadUpstreamList;
    if(modal){
      modal.addEventListener('click', function(e){
        if(e.target && e.target.id === 'upstreamSyncModal') closeUpstreamSync();
      });
    }
    const stSel = _el('usStatus');
    if(stSel) stSel.addEventListener('change', loadUpstreamList);
    const dirSel = _el('usDir');
    if(dirSel) dirSel.addEventListener('change', loadUpstreamList);
    const qEl = _el('usQuery');
    let qTimer = null;
    if(qEl){
      qEl.addEventListener('input', function(){
        clearTimeout(qTimer);
        qTimer = setTimeout(loadUpstreamList, 180);
      });
    }

    const tp = _el('usTabParent');
    const tm = _el('usTabMine');
    const tmg = _el('usTabMerge');
    const td2 = _el('usTabDiff2');
    if(tp) tp.onclick = function(){ _setActiveTab('parent'); };
    if(tm) tm.onclick = function(){ _setActiveTab('mine'); };
    if(tmg) tmg.onclick = function(){ _setActiveTab('merge'); };
    if(td2) td2.onclick = function(){ _setActiveTab('diff2'); };

    const ed = _el('usMergeEditor');
    if(ed){
      ed.addEventListener('input', function(){
        _us.editorDirty = true;
        _updateConflictUi();
      });
    }
    const rm = _el('usResolveMine');
    const rp = _el('usResolveParent');
    if(rm) rm.onclick = function(){ _resolveConflicts('mine'); };
    if(rp) rp.onclick = function(){ _resolveConflicts('parent'); };

    const bm = _el('usBtnApplyMerge');
    const bp = _el('usBtnTakeParent');
    const bk = _el('usBtnKeepMine');
    if(bm) bm.onclick = function(){ applyUpstreamAction('apply_merge'); };
    if(bp) bp.onclick = function(){ applyUpstreamAction('take_parent'); };
    if(bk) bk.onclick = function(){ applyUpstreamAction('keep_mine'); };

    document.addEventListener('keydown', function(e){
      if(e.key === 'Escape' && modal && modal.classList.contains('show')){
        closeUpstreamSync();
      }
    });
  }

  window.openUpstreamSync = openUpstreamSync;
  window.closeUpstreamSync = closeUpstreamSync;
  window.refreshUpstreamSyncBadge = refreshUpstreamSyncBadge;

  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', _bind);
  }else{
    _bind();
  }
})();
