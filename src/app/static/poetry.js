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
    const stale = Boolean(job?.plan && fingerprint !== JSON.stringify(read()));
    byId('generate-plan').disabled = !loaded || busy;
    byId('generate-audio').disabled = busy || stale || !job?.plan;
    byId('play-performance').disabled = busy || stale || !job?.audio_ready;
    byId('generate-audio').textContent = job?.audio_ready ? '2. 重新生成音频' : '2. 生成音频';
    byId('play-performance').textContent = job?.controls_possible ? '3. 再次下发机器人' : '3. 下发机器人';
    byId('cancel-performance').hidden = !active;
    form.querySelectorAll('input, textarea, select').forEach((element) => { element.disabled = busy; });
    byId('poetry-cipai-field').hidden = byId('poetry-form').value !== 'ci';
    const original = radios.find((radio) => radio.checked).value === 'original';
    byId('poetry-source-field').hidden = original;
    byId('poetry-topic-label').textContent = original ? '创作主题' : '诗词题目';
    feedback(byId('poetry-feedback'), stale ? '要求已修改，请重新生成方案后继续。' : '', stale);
  }

  function show(value) {
    job = value;
    if (!job) { update(); return; }
    feedback(byId('performance-feedback'), job.message, ['failed', 'unknown'].includes(job.state));
    const view = JSON.stringify([job.id, job.plan]);
    if (job.plan && renderedPlan !== view) {
      renderedPlan = view;
      const plan = job.plan;
      byId('plan-title').textContent = plan.title;
      byId('plan-note').textContent = [plan.era, plan.author, plan.source_note].filter(Boolean).join(' · ');
      byId('plan-lines').replaceChildren(...plan.lines.map((line) => {
        const row = document.createElement('tr');
        [line.text, line.direction, line.expression, line.action || '延续当前动作'].forEach((text) => {
          const cell = document.createElement('td');
          cell.textContent = text;
          row.append(cell);
        });
        return row;
      }));
      byId('plan-table-wrap').hidden = false;
    }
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
