'use strict';

(() => {
  const form = byId('poetry-brief');
  const fields = {
    topic: 'poetry-topic', source_text: 'poetry-source', form: 'poetry-form', cipai: 'poetry-cipai',
    voice: 'poetry-voice', soundscape: 'poetry-soundscape', requirements: 'poetry-requirements',
  };
  const radios = [...form.querySelectorAll('[name="poetry-kind"]')];
  const settled = ['ready', 'audio_ready', 'succeeded', 'failed', 'cancelled', 'unknown'];
  const storage = 'poetry-brief-v2';
  let job = null;
  let submitting = false;
  let loaded = false;
  let timer;
  let renderedPlan = '';
  let fingerprint = '';
  let dialogueJob = '';
  let dialogueCount = 0;
  let dialogueAttempt = 0;
  const speakers = {
    user: { name: '你', icon: ['M20 21v-2a7 7 0 0 0-14 0v2', 'M17 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0'] },
    generator: { name: '生成智能体', icon: ['m15 4 5 5-10 10-6 1 1-6L15 4Z', 'm12 7 5 5', 'M4 23h16'] },
    validator: { name: '方案校验', icon: ['M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6l-8-3Z', 'm8 12 3 3 5-6'] },
  };

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function messageNode(entry) {
    const speaker = speakers[entry.actor];
    const row = element('article', `chat-message chat-${entry.actor}`);
    const avatar = element('span', 'chat-avatar');
    avatar.setAttribute('aria-hidden', 'true');
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 26 26');
    speaker.icon.forEach((shape) => {
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', shape);
      svg.append(path);
    });
    avatar.append(svg);
    const body = element('div', 'chat-body');
    const meta = element('div', 'chat-meta');
    meta.append(element('strong', '', speaker.name));
    const badges = { passed: '通过', rejected: '未通过' };
    if (entry.actor === 'generator') meta.append(element('span', 'chat-caption', `方案 ${entry.candidate || 1} · 整体解读`));
    if (entry.status !== 'complete') {
      meta.append(element('span', `chat-badge badge-${entry.status}`, badges[entry.status]));
    }
    const bubble = element('div', 'chat-bubble');
    bubble.append(element('p', '', entry.content || '本次未返回可展示的整体解读。'));
    if (entry.issues?.length) {
      const issues = element('ul', 'chat-issues');
      entry.issues.forEach((issue) => issues.append(element('li', '', issue)));
      bubble.append(issues);
    }
    body.append(meta, bubble);
    row.append(avatar, body);
    return row;
  }

  function showDialogue(value) {
    const viewport = byId('dialogue-scroll');
    const log = byId('dialogue-log');
    const entries = value?.dialogue || [];
    const changedJob = dialogueJob !== (value?.id || '');
    const follow = changedJob || viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight < 80;
    let changed = changedJob || entries.length !== dialogueCount;
    if (changedJob || entries.length < dialogueCount) {
      dialogueJob = value?.id || '';
      dialogueCount = 0;
      dialogueAttempt = 0;
      log.replaceChildren();
      if (value) {
        const spec = value.spec;
        const text = [
          spec.kind === 'original' ? `请围绕「${spec.topic}」创作诗词与朗诵方案。` : `请为${spec.topic ? `《${spec.topic}》` : '以下诗词'}安排朗诵。`,
          spec.source_text ? `原文：\n${spec.source_text}` : '',
          spec.requirements ? `补充要求：${spec.requirements}` : '',
        ].filter(Boolean).join('\n\n');
        log.append(messageNode({ actor: 'user', status: 'complete', content: text }));
      }
    }
    entries.slice(dialogueCount).forEach((entry) => {
      if (entry.attempt !== dialogueAttempt) {
        dialogueAttempt = entry.attempt;
        log.append(element('p', 'chat-round', `第 ${entry.attempt} 轮生成`));
      }
      log.append(messageNode(entry));
    });
    dialogueCount = entries.length;
    byId('dialogue-empty').hidden = Boolean(value);
    const active = value?.state === 'generating';
    const pending = byId('dialogue-pending');
    const progress = byId('dialogue-progress');
    changed ||= pending.hidden === active || (active && progress.textContent !== value.message);
    pending.hidden = !active;
    progress.textContent = active ? value.message : '';
    const badge = byId('dialogue-state');
    badge.textContent = active ? '生成中' : value?.plan ? '已选择' : value?.plans?.length ? '待选择' : value ? '已停止' : '等待开始';
    badge.classList.toggle('is-live', active);
    byId('dialogue-count').textContent = value ? `${entries.length + 1} 条记录` : '尚无对话';
    if (value && !entries.length && !active) {
      byId('dialogue-empty').hidden = false;
      byId('dialogue-empty').querySelector('p').textContent = '此任务尚未保存对话记录';
      byId('dialogue-empty').querySelector('span:last-child').textContent = '后续生成的方案会在这里记录解读与校验过程。';
    }
    if (changed && follow) viewport.scrollTop = viewport.scrollHeight;
  }

  function read() {
    const data = Object.fromEntries(Object.entries(fields).map(([key, id]) => [key, byId(id).value.trim()]));
    data.kind = radios.find((radio) => radio.checked).value;
    data.target_seconds = byId('poetry-seconds').value ? byId('poetry-seconds').valueAsNumber : null;
    if (data.form !== 'ci') data.cipai = '';
    return data;
  }

  function fill(spec) {
    Object.entries(fields).forEach(([key, id]) => { byId(id).value = spec[key] ?? ''; });
    radios.forEach((radio) => { radio.checked = radio.value === spec.kind; });
    byId('poetry-seconds').value = spec.target_seconds ?? '';
  }

  function update() {
    const active = Boolean(job && !settled.includes(job.state));
    const busy = submitting || active;
    const stale = Boolean(job?.plans?.length && fingerprint !== JSON.stringify(read()));
    byId('generate-plan').disabled = !loaded || busy;
    byId('generate-audio').disabled = busy || stale || !job?.plan;
    byId('play-performance').disabled = busy || stale || !job?.audio_ready;
    byId('generate-audio').textContent = job?.audio_ready ? '2. 重新生成音频' : '2. 生成音频';
    byId('play-performance').textContent = job?.controls_possible ? '3. 再次下发机器人' : '3. 下发机器人';
    byId('cancel-performance').hidden = !active;
    byId('plan-options').querySelectorAll('button').forEach((button) => {
      button.disabled = busy || stale;
    });
    form.querySelectorAll('input, textarea, select').forEach((element) => { element.disabled = busy; });
    byId('poetry-cipai-field').hidden = byId('poetry-form').value !== 'ci';
    const original = radios.find((radio) => radio.checked).value === 'original';
    byId('poetry-source-field').hidden = original;
    byId('poetry-topic-label').textContent = original ? '创作主题' : '诗词题目';
    feedback(byId('poetry-feedback'), stale ? '要求已修改，请重新生成方案后继续。' : '', stale);
  }

  function show(value) {
    job = value;
    showDialogue(job);
    const view = JSON.stringify([job?.id, job?.plans, job?.selected_plan]);
    if (renderedPlan !== view) {
      renderedPlan = view;
      byId('plan-note').textContent = job?.plans?.length
        ? job.plan ? `已选择方案 ${job.selected_plan + 1}。切换方案后需重新生成音频。` : '比较正文与逐句安排，选择一个方案后生成音频。'
        : '输入题目，一次生成 3 个完整方案，由你选择。';
      byId('plan-options').replaceChildren(...(job?.plans || []).map((plan, index) => {
        const selected = job.selected_plan === index;
        const card = element('article', `plan-option${selected ? ' is-selected' : ''}`);
        const header = element('div', 'plan-option-heading');
        const title = element('h3', '', `方案 ${index + 1} · ${plan.title}`);
        const choose = element('button', `button${selected ? ' primary' : ''}`, selected ? '已选择' : `选择方案 ${index + 1}`);
        choose.type = 'button';
        choose.setAttribute('aria-pressed', String(selected));
        choose.addEventListener('click', () => selectPlan(index));
        header.append(title, choose);
        card.append(header, element('p', 'plan-source', [plan.era, plan.author, plan.source_note].filter(Boolean).join(' · ')));
        const wrap = element('div', 'plan-table-wrap');
        const table = element('table', 'plan-table');
        const head = element('thead');
        const headings = element('tr');
        ['正文', '语气', '表情', '动作'].forEach((label) => {
          const cell = element('th', '', label);
          cell.scope = 'col';
          headings.append(cell);
        });
        head.append(headings);
        const body = element('tbody');
        plan.lines.forEach((line) => {
          const row = element('tr');
          [line.text, line.direction, line.expression, line.action || '延续当前动作']
            .forEach((text) => row.append(element('td', '', text)));
          body.append(row);
        });
        table.append(head, body);
        wrap.append(table);
        card.append(wrap);
        return card;
      }));
    }
    if (!job) { update(); return; }
    feedback(byId('performance-feedback'), job.message, ['failed', 'unknown'].includes(job.state));
    const labels = { requested: '已请求', started: '执行中', ended: '已完成', interrupted: '已中断', failed: '失败' };
    byId('performance-actions').textContent = Object.values(job.actions)
      .map((action) => `${action.name}：${labels[action.state] || action.state}`).join('；');
    byId('audio-section').hidden = !job.audio_ready;
    if (job.audio_ready) {
      const url = `/api/performances/${job.id}/audio`;
      const audioVersion = job.audio_attempt?.id || job.id;
      if (byId('poetry-audio').dataset.version !== audioVersion) {
        byId('poetry-audio').removeAttribute('src');
        byId('poetry-audio').dataset.version = audioVersion;
      }
      if (byId('poetry-audio').getAttribute('src') !== url) byId('poetry-audio').src = url;
      byId('download-audio').href = url;
      byId('download-audio').download = `${job.plan.title.replace(/[<>:"/\\|?*]/g, '_')}-朗诵.wav`;
    } else {
      byId('poetry-audio').pause();
      byId('poetry-audio').removeAttribute('src');
    }
    update();
  }

  async function watch(restore = false) {
    clearTimeout(timer);
    try {
      const { performance } = await api(job ? `performances/${job.id}` : 'performances');
      if (restore && performance) {
        fill(performance.spec);
        fingerprint = JSON.stringify(read());
      }
      loaded = true;
      show(performance);
      if (job && !settled.includes(job.state)) timer = setTimeout(watch, 1000);
    } catch (error) {
      feedback(byId('performance-feedback'), error.message + ' 正在重新查询…', true);
      timer = setTimeout(() => watch(restore), 3000);
    }
  }

  async function submit(stage) {
    if (submitting || (job && !settled.includes(job.state))) return;
    if (stage === 'generate' && !form.reportValidity()) return;
    if (stage === 'generate' && !state.config?.api_ready) {
      openSettings('请先配置当前模型服务的 API Key。');
      return;
    }
    if (stage !== 'generate' && (!job || fingerprint !== JSON.stringify(read()))) return;
    const spec = read();
    const path = stage === 'generate' ? 'performances' : `performances/${job.id}/${stage}`;
    const requestId = 'job-' + crypto.randomUUID().replaceAll('-', '');
    const data = stage === 'generate' ? { ...spec, id: requestId } : { id: requestId };
    submitting = true;
    clearTimeout(timer);
    update();
    feedback(byId('performance-feedback'), '正在提交…');
    try {
      const { performance } = await api(path, data);
      if (stage === 'generate') fingerprint = JSON.stringify(spec);
      show(performance);
      await watch();
    } catch (error) {
      // Query instead of resubmitting: a lost response must not replay robot controls.
      job = null;
      loaded = false;
      await watch();
      feedback(byId('performance-feedback'), error.message, true);
    } finally {
      submitting = false;
      update();
    }
  }

  async function selectPlan(index) {
    if (submitting || !job || !settled.includes(job.state) || fingerprint !== JSON.stringify(read())) return;
    submitting = true;
    clearTimeout(timer);
    update();
    try {
      const { performance } = await api(`performances/${job.id}/select`, { plan_index: index });
      show(performance);
    } catch (error) {
      await watch();
      feedback(byId('performance-feedback'), error.message, true);
    } finally {
      submitting = false;
      update();
    }
  }

  form.addEventListener('submit', (event) => { event.preventDefault(); submit('generate'); });
  byId('generate-audio').addEventListener('click', () => submit('audio'));
  byId('play-performance').addEventListener('click', () => submit('play'));
  byId('cancel-performance').addEventListener('click', async () => {
    if (!job) return;
    try {
      const { performance } = await api(`performances/${job.id}/cancel`, {});
      show(performance);
    } catch (error) {
      feedback(byId('performance-feedback'), error.message, true);
    }
  });
  form.addEventListener('input', () => {
    update();
    try { localStorage.setItem(storage, JSON.stringify(read())); } catch { /* Editing remains available. */ }
  });
  window.addEventListener('poetry-config-updated', update);
  try {
    const saved = JSON.parse(localStorage.getItem(storage));
    if (saved) fill(saved);
  } catch { /* Use defaults if the draft cannot be restored. */ }
  update();
  watch(true);
})();
