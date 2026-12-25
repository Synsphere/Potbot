"""Self-contained queue dashboard assets, with no third-party scripts or storage."""

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Potbot Â· Jobs</title><link rel="stylesheet" href="/assets/dashboard.css">
<script src="/assets/dashboard.js" defer></script></head>
<body><header><div><p class="eyebrow">POTBOT</p><h1>Jobs &amp; models</h1></div>
<div id="connection" role="status">Disconnected</div></header>
<main><section class="connection card"><h2>Connect to your workspace</h2>
<form id="connect-form"><label>Access token<input id="token" type="password" autocomplete="off" required></label>
<button type="submit">Connect</button><button type="button" id="disconnect">Disconnect</button></form>
<p class="muted">The token stays in this tab's memory. Closing or disconnecting clears it.</p>
<p id="notice" role="status" aria-live="polite"></p></section>
<section class="card"><div class="section-heading"><h2>Queue</h2><button id="refresh">Refresh</button></div>
<div id="queue" class="metrics"><span class="muted">Connect to see the current queue.</span></div></section>
<div class="columns"><section class="card"><div class="section-heading"><h2>Jobs</h2>
<label>State<select id="state"><option value="">All states</option><option>queued</option><option>running</option>
<option>cancelling</option><option>succeeded</option><option>failed</option><option>cancelled</option><option>indeterminate</option></select></label></div>
<div class="table-scroll"><table><thead><tr><th>Job</th><th>State</th><th>Progress</th><th>Updated</th></tr></thead>
<tbody id="jobs"></tbody></table></div><p id="empty" class="muted">No jobs loaded.</p>
<div class="pagination"><button id="previous" disabled>Previous</button><button id="next" disabled>Next</button></div></section>
<section class="card"><div class="section-heading"><h2>Job detail</h2><button id="cancel" disabled>Request cancellation</button></div>
<p id="selected-label" class="muted">Select a job to inspect its state and events.</p>
<pre id="detail" tabindex="0"></pre><h3>Live events</h3><ol id="events" class="events"></ol>
<button id="events-more" disabled>Load more event history</button></section></div>
<section class="card"><div class="section-heading"><h2>Submit a model job</h2><span class="muted">Requires an existing active task and configured provider.</span></div>
<form id="submit-form" novalidate><div class="form-grid">
<label>Task episode ID<input id="episode" required placeholder="00000000-0000-0000-0000-000000000000"></label>
<label>Provider<select id="provider" required><option value="">Select a provider</option></select></label>
<label>Model ID<input id="model" list="model-options" required placeholder="Exact provider model ID"><datalist id="model-options"></datalist></label>
<label>Role<select id="role"><option value="reasoning">Reasoning</option><option value="coding">Coding</option><option value="evaluation">Evaluation</option><option value="research">Research</option><option value="extraction">Extraction</option><option value="planning">Planning</option><option value="steering">Steering</option><option value="tool_selection">Tool selection</option><option value="classification">Classification</option><option value="adjudication">Adjudication</option><option value="synthesis">Synthesis</option></select></label>
<label>Maximum output tokens<input id="output-limit" type="number" min="1" max="131072" value="2048" required></label>
</div><label>Prompt<textarea id="prompt" rows="5" required></textarea></label>
<details><summary>Advanced: submit a complete job payload</summary>
<p class="muted">Optional JSON replaces the fields above. Use selected_models for multiple explicitly granted models.</p>
<textarea id="advanced" rows="8" spellcheck="false" aria-label="Complete job payload JSON"></textarea></details>
<button type="submit" id="submit">Add to queue</button></form></section>
<section class="card" id="routing" hidden>
<div class="section-heading"><h2>Automatic routing</h2><button type="button" id="routes-refresh">Refresh snapshot</button></div>
<p class="muted" id="routing-note" role="status"></p>
<div class="table-scroll"><table><thead><tr><th>Task</th><th>Target</th><th>Preferred model</th><th>Ordered fallbacks</th><th>Reason</th></tr></thead>
<tbody id="route-choices"></tbody></table></div></section>
<section class="card" id="step-routing" hidden>
<h2>Checked reasoning</h2>
<p class="muted">Inspect the choices saved when a plan started. A fallback here was available for comparison. It does not trigger a retry.</p>
<form id="step-form"><label>Reasoning run ID<input id="step-run" required maxlength="36" autocomplete="off" spellcheck="false" placeholder="00000000-0000-0000-0000-000000000000"></label>
<button id="step-read">Inspect choices</button></form>
<p class="muted" id="step-note" role="status"></p>
<div id="step-report"></div></section>
<section class="card"><div class="section-heading"><h2>Model catalogue</h2><button id="discover">Discover selected provider's models</button></div>
<p class="muted">Discovery lists the provider's available catalogue. Text capabilities and server policy determine which models can run specialized model jobs.</p>
<div class="table-scroll"><table><thead><tr><th>Provider</th><th>Model</th><th>Capabilities / roles</th><th>Availability</th></tr></thead><tbody id="models"></tbody></table></div></section>
</main><footer>Potbot Â· Durable jobs Â· <a href="/openapi.json">REST API schema</a></footer></body></html>
"""

DASHBOARD_CSS = """
#models small{display:block;margin-top:4px}#models .variant-identity{margin-top:4px;padding-top:4px}#models .variant-identity code{display:block;overflow-wrap:anywhere;max-width:36ch}
#step-form{grid-template-columns:minmax(220px,420px) auto;align-items:end;justify-content:start}#step-note{margin:14px 0}#step-report table{min-width:760px;table-layout:fixed}#step-report th:first-child{width:13%}#step-report td,#step-report small{overflow-wrap:anywhere}#step-report small{display:block;margin:4px 0;color:#b9c9dc;font-size:12px}#step-report strong{color:#7ce6c4}#step-report td>div+div{margin-top:12px}#step-report details{border:0;padding-top:6px}#step-report summary{color:#94e5d1}@media(max-width:600px){#step-form{grid-template-columns:1fr}}
:root{color-scheme:dark;font-family:Inter,ui-sans-serif,system-ui,sans-serif;background:#0e1420;color:#e2e9f3;font-size:15px;line-height:1.5}
*{box-sizing:border-box}body{margin:0}header,main,footer{max-width:1440px;margin:auto;padding:24px}header{display:flex;align-items:center;justify-content:space-between;gap:24px;padding-top:32px}
h1,h2,h3,p{margin-top:0}h1{font-size:28px;margin-bottom:0;font-weight:650;letter-spacing:-.03em}h2{font-size:18px;margin-bottom:16px}h3{font-size:15px}.eyebrow{font-size:11px;letter-spacing:.2em;color:#7ce6c4;margin-bottom:8px}.muted,footer{color:#98a7bb;font-size:13px}#connection{padding:7px 12px;border:1px solid #34465c;border-radius:20px;font-size:13px}main{display:grid;gap:20px;padding-top:0}.card{background:#172130;border:1px solid #2c3b50;border-radius:14px;padding:22px;min-width:0}.columns{display:grid;grid-template-columns:1.15fr 1fr;gap:20px}.section-heading{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}.section-heading h2{margin-bottom:12px}form{display:grid;gap:16px}.connection form{grid-template-columns:minmax(180px,1fr) auto auto;align-items:end;max-width:820px}.connection .muted{margin:10px 0 0}label{display:grid;gap:6px;font-size:13px;color:#b9c9dc}input,select,textarea,button{font:inherit}input,select,textarea{width:100%;border:1px solid #41516a;background:#101925;color:#e2e9f3;border-radius:7px;padding:10px;min-width:0}textarea{resize:vertical;font-family:ui-monospace,monospace}button{border:1px solid #477767;background:#21483e;color:#d6fff0;border-radius:7px;padding:9px 13px;cursor:pointer;white-space:nowrap}button:hover{background:#2b6052}button:disabled{opacity:.4;cursor:default}button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:2px solid #7ce6c4;outline-offset:3px}.metrics{display:flex;gap:12px;flex-wrap:wrap}.metric{background:#101925;border-radius:9px;padding:12px 18px;min-width:110px}.metric strong{display:block;font-size:24px}.metric span{text-transform:capitalize;font-size:12px;color:#a1b2c9}.table-scroll{overflow:auto}#routing table{min-width:680px}#routing td{overflow-wrap:anywhere}#routing strong{color:#7ce6c4;font-weight:600}#routing small{display:block;color:#b9c9dc;font-size:12px;margin-top:3px}#routing td:first-child{text-transform:capitalize}#routing ol{padding-left:16px;margin:0}table{border-collapse:collapse;width:100%;font-size:13px;text-align:left}th{font-weight:500;color:#98a7bb}td,th{padding:12px 9px;border-bottom:1px solid #2c3b50;vertical-align:top}td button{font:inherit;background:none;border:none;padding:0;text-decoration:underline;color:#94e5d1;max-width:180px;overflow-wrap:anywhere;white-space:normal}.pagination{display:flex;justify-content:space-between;margin-top:16px}.form-grid{display:grid;grid-template-columns:2fr 1fr 1.5fr 1fr 1fr;gap:14px}pre{background:#101925;border-radius:8px;padding:12px;white-space:pre-wrap;overflow-wrap:anywhere;max-height:360px;overflow:auto;font-size:12px}pre:empty{display:none}.events{padding-left:20px;max-height:350px;overflow:auto;font-family:ui-monospace,monospace;font-size:12px;overflow-wrap:anywhere}.events li{padding:8px 0;border-bottom:1px solid #2c3b50}details{border-top:1px solid #2c3b50;padding-top:12px}summary{cursor:pointer;font-size:13px}details p{margin-top:12px}#submit{justify-self:start}#notice:not(:empty){margin:12px 0 0;color:#ffd79e}footer{padding-top:0}a{color:#94e5d1}@media(max-width:980px){.columns{grid-template-columns:1fr}.form-grid{grid-template-columns:1fr 1fr}}@media(max-width:600px){header,main,footer{padding-left:14px;padding-right:14px}.card{padding:16px}.connection form,.form-grid{grid-template-columns:1fr}.section-heading{align-items:flex-start}h1{font-size:24px}}
"""

DASHBOARD_JS = """'use strict';
(() => {
  const $ = id => document.getElementById(id);
  let token = '', socket = null, cursor = 0, reconnectTimer = null, refreshTimer = null;
  let selected = null, eventCursor = 0, pageCursor = null, nextCursor = null, pages = [], models = [];
  let connected = false, refreshing = false, refreshAgain = false, generation = 0;
  const states = ['queued','running','cancelling','succeeded','failed','cancelled','indeterminate'];
  const notice = message => { $('notice').textContent = message; };
  const envelope = payload => ({schema_version:1, request_id:crypto.randomUUID(), idempotency_key:crypto.randomUUID(), payload});
  const asText = value => typeof value === 'string' ? value : JSON.stringify(value);
  const node = (tag, text, className) => {const item=document.createElement(tag); if(text!==undefined)item.textContent=text; if(className)item.className=className; return item;};
  async function api(path, options={}, raw=false) {
    if (!token) throw new Error('Connect to your workspace first.');
    const response = await fetch(path, {...options, cache:'no-store', headers:{'Authorization':'Bearer '+token, ...(options.body?{'Content-Type':'application/json'}:{}), ...options.headers}});
    const value = await response.json();
    if (!response.ok || value.error) throw new Error(value.error?.message || 'The request could not be completed.');
    return raw ? value : value.data;
  }
  function disconnect() {
    connected=false; generation++; token=''; cursor=0; selected=null; eventCursor=0; pageCursor=null; nextCursor=null; pages=[]; models=[];
    clearSteps(); $('step-run').value=''; $('step-routing').hidden=true;
    routesView(null); $('routes-refresh').disabled=false;
    clearTimeout(reconnectTimer); clearTimeout(refreshTimer); reconnectTimer=null; refreshTimer=null;
    if(socket){const old=socket; socket=null; old.close();}
    $('token').value=''; $('connection').textContent='Disconnected'; $('jobs').replaceChildren(); $('models').replaceChildren(); $('queue').replaceChildren(); $('events').replaceChildren(); $('detail').textContent=''; $('selected-label').textContent='Select a job to inspect its state and events.'; $('cancel').disabled=true; $('next').disabled=true; $('previous').disabled=true; $('events-more').disabled=true;
  }
  function queueView(data) {
    const counts = data.counts || data.states || data;
    $('queue').replaceChildren(...states.map(state=>{const el=node('div',undefined,'metric');el.append(node('strong',String(counts[state]??0)),node('span',state));return el;}));
  }
  function progressText(job) {
    const p=job.progress||{}; return [p.stage,p.completed!==undefined ? String(p.completed)+(p.total!==null&&p.total!==undefined?'/'+p.total:''):''].filter(Boolean).join(' Â· ') || 'â€”';
  }
  async function selectJob(id) {
    selected=id; eventCursor=0; $('events').replaceChildren(); $('selected-label').textContent=id;
    const current=generation;
    try { const [job, events]=await Promise.all([api('/v1/jobs/'+encodeURIComponent(id)),api('/v1/jobs/'+encodeURIComponent(id)+'/events?limit=200')]);
      if(!connected || current!==generation || selected!==id)return;
      detailView(job); events.items.forEach(appendEvent); eventCursor=events.next_cursor; $('events-more').disabled=!events.has_more;
    } catch(error){notice(error.message);}
  }
  function detailView(job) {
    $('detail').textContent=JSON.stringify(job,null,2);
    $('cancel').disabled=!['queued','running'].includes(job.state);
  }
  function appendEvent(event) {
    if(!selected || event.job_id!==selected)return;
    const id=String(event.sequence);
    if([...$('events').children].some(el=>el.dataset.sequence===id))return;
    const item=node('li', '#'+id+' '+event.event_type+' '+JSON.stringify(event.data||{}));item.dataset.sequence=id;
    $('events').append(item);while($('events').children.length>500)$('events').firstChild.remove();
    $('events').scrollTop=$('events').scrollHeight;
  }
  async function refresh() {
    if(!connected)return;
    if(refreshing){refreshAgain=true;return;}
    refreshing=true; const current=generation;
    try {
      const query=new URLSearchParams({limit:'30'}); if($('state').value)query.set('state',$('state').value);if(pageCursor)query.set('after',pageCursor);
      const [queue,jobs]=await Promise.all([api('/v1/queue'),api('/v1/jobs?'+query)]);
      if(!connected || current!==generation)return;
      if(socket===null && cursor===0 && Number.isSafeInteger(queue.event_cursor) && Number.isSafeInteger(jobs.event_cursor))cursor=Math.min(queue.event_cursor,jobs.event_cursor);
      queueView(queue);$('jobs').replaceChildren(...jobs.items.map(job=>{
        const row=node('tr'), id=node('td'), button=node('button',job.id);button.addEventListener('click',()=>selectJob(job.id));id.append(button);
        row.append(id,node('td',job.state),node('td',progressText(job)),node('td',job.updated_at||job.created_at||'â€”'));return row;
      }));
      $('empty').textContent=jobs.items.length?'':'No jobs match this view.';nextCursor=jobs.next_cursor;$('next').disabled=!nextCursor;$('previous').disabled=!pages.length;
      if(selected){const job=await api('/v1/jobs/'+encodeURIComponent(selected));if(current===generation&&job.id===selected)detailView(job);}
    }catch(error){notice(error.message);}finally{refreshing=false;if(refreshAgain){refreshAgain=false;queueRefresh();}}
  }
  function queueRefresh(){if(!refreshTimer)refreshTimer=setTimeout(()=>{refreshTimer=null;refresh();},150);}
  function stream() {
    if(!connected)return;
    const current=generation;
    const target=new URL('/v1/jobs/stream',location.href);target.protocol=location.protocol==='https:'?'wss:':'ws:';
    const ws=new WebSocket(target);socket=ws;
    ws.onopen=()=>ws.send(JSON.stringify({type:'authenticate',token,after:cursor}));
    ws.onmessage=message=>{if(current!==generation)return;try{const value=JSON.parse(message.data);
      if(value.type==='ready'){$('connection').textContent='Live';notice('');}
      else if(value.type==='event'){if(value.cursor>cursor){cursor=value.cursor;appendEvent(value.event);queueRefresh();}}
      else if(value.type==='error')notice(value.error?.message||'The update stream is unavailable.');
    }catch(_error){notice('Received an unsupported update.');}};
    ws.onclose=event=>{if(current!==generation||!connected)return;socket=null;
      if(event.code===1008){disconnect();$('connection').textContent='Authentication or scope changed';notice('Reconnect with a valid workspace token.');return;}
      $('connection').textContent='Reconnectingâ€¦';reconnectTimer=setTimeout(stream,2000);
    };
    ws.onerror=()=>{if(current===generation)$('connection').textContent='Connection interrupted';};
  }
  const routeReasons = {
    local:'Local deployment', parameters:'Parameter count', runner_peak_bytes:'Lower peak memory',
    loaded_max_bytes:'Smaller loaded size', stored_bytes:'Stored size', tokens:'Fewer tokens',
    elapsed_ms:'Less inference time', passed:'More correct answers', provider:'Provider name breaks tie',
    model:'Model name breaks tie', only_eligible:'Only eligible model', tied:'Equal ranking',
    awaiting_scan:'Waiting for scan', stale:'Scan expired', disabled:'Routing disabled',
    insufficient_evidence:'More tests needed', no_evidence:'No results yet', no_eligible_model:'No eligible model',
    configuration_changed_restart_required:'Configuration changed. Restart required.',
    unattainable_target:'No finite sample can meet this target', grant_required:'grant required',
  };
  const reasonText = code => Object.hasOwn(routeReasons,code) ? routeReasons[code] : String(code).replaceAll('_',' ');
  function routesView(snapshot) {
    const rows=$('route-choices'), note=$('routing-note');
    rows.replaceChildren(); note.textContent='';
    $('routing').hidden=!snapshot?.decisions;
    if(!snapshot?.decisions)return;
    note.textContent='Snapshot at '+new Date().toLocaleTimeString()+' Â· '+reasonText(snapshot.state)+'. Potbot rechecks eligibility before dispatch.';
    for(const role of Object.keys(snapshot.decisions))for(const level of ['simple','standard','complex']){
      const branch=snapshot.decisions[role]?.[level];
      if(!branch)continue;
      const row=node('tr'), task=node('td',role), target=node('td',branch.target_percent+'%');
      task.append(node('small',level));
      if(branch.required)target.append(node('small',branch.required+' tests'));
      const first=branch.preferred, preferred=node('td'), fallbacks=node('td'), why=node('td',reasonText(first?.reason||branch.state));
      if(first){
        preferred.append(node('strong',first.model),node('small',first.provider+' Â· '+first.passed+'/'+first.completed+' passed'));
        if(first.quality_evidence)preferred.append(node('small','Portable quality: '+first.quality_evidence.source_passed+'/'+first.quality_evidence.source_total+' source; '+first.quality_evidence.paired_cases+' paired'));
      }else preferred.textContent='â€”';
      if(branch.fallbacks.length){
        const list=node('ol');
        for(const model of branch.fallbacks)list.append(node('li',model.provider+' / '+model.model));
        fallbacks.append(list);
      }else fallbacks.textContent='â€”';
      for(const [code,count] of Object.entries(branch.excluded))why.append(node('small',count+' '+reasonText(code)));
      row.append(task,target,preferred,fallbacks,why); rows.append(row);
    }
  }
  $('routes-refresh').addEventListener('click',async()=>{
    const current=generation;
    $('routes-refresh').disabled=true;
    try{
      const data=await api('/v1/potbot/models');
      if(current===generation)routesView(data.automatic_routing);
    }catch(error){
      if(current===generation){$('route-choices').replaceChildren();$('routing-note').textContent='Snapshot unavailable. Try refreshing again.';}
    }finally{if(current===generation)$('routes-refresh').disabled=false;}
  });
  let stepRead=0;
  function clearSteps(){
    stepRead++; $('step-report').replaceChildren(); $('step-note').textContent=''; $('step-read').disabled=false;
  }
  function stepChoices(report){
    if(report?.schema!=='potbot-reasoning-routes/v1'||report.basis!=='plan_start'||report.stages?.length!==3)throw new Error();
    const names=['Draft','Critique','Synthesis'], roles=['hypothesis_generator','critic','synthesizer'];
    const reasons={
      single_plan:'One configuration supplied', declared_order:'First available in the plan', qualified_specialization:'First qualified model for specialization and difficulty',
      verified_alternative:'Alternative passed the two latest checks after the first choice failed twice',
      comparison_trial:'Comparison after two failures', repeated_input_trial:'Trial on a repeated input',
      lower_reported_tokens:'Fewer reported tokens on matched inputs', lower_verified_cost:'Lower measured cost on matched inputs',
      signed_protected_study:'Reviewed study', no_new_comparison:'No new comparison available',
      unrecorded:'No decision reason recorded', no_snapshot:'No history saved for this run'
    };
    function profile(item){
      const box=node('div'), grades=item.comparable_tasks, h=item.history;
      box.append(node('strong',item.model));
      if(grades&&(grades.passed||grades.failed))box.append(node('small',grades.passed+' passed Â· '+grades.failed+' failed on comparable tasks'));
      else box.append(node('small','No comparable grades recorded'));
      const info=node('details'); info.append(node('summary','Evidence and identity'));
      info.append(node('small','Stage history Â· '+h.adopted+' of '+h.attempts+' adopted Â· '+h.completed_workflows+' workflows completed'));
      info.append(node('small','Reviews Â· '+h.reviewed_acceptable+' acceptable Â· '+h.reviewed_regression+' regression Â· '+h.reviewed_inconclusive+' inconclusive'));
      if(h.fact_passes+h.fact_failures)info.append(node('small','Fact checks Â· '+h.fact_passes+' passed Â· '+h.fact_failures+' failed'));
      for(const [key,label] of [['runtime_sha256','Runtime'],['recipe_sha256','Recipe'],['evaluation_plan_sha256','Evaluation'],['policy_id','Policy'],['epoch','Epoch'],['review_id','Review']]){
        info.append(node('small',label+' Â· '+(item[key]??'Unavailable')));
      }
      box.append(info);return box;
    }
    const scroll=node('div',undefined,'table-scroll'), table=node('table'), header=node('tr');
    for(const title of ['Stage','Selected at start','Available fallbacks','Reason'])header.append(node('th',title));
    table.append(header);
    report.stages.forEach((stage,i)=>{
      if(stage.role!==roles[i]||!Object.hasOwn(reasons,stage.reason))throw new Error();
      const row=node('tr'), selected=node('td'), others=node('td'), why=node('td',reasons[stage.reason]);
      if(stage.selected)selected.append(profile(stage.selected));else selected.textContent='Unknown';
      if(stage.fallbacks.length)for(const option of stage.fallbacks)others.append(profile(option));
      else others.textContent='â€”';
      for(const option of stage.excluded)why.append(node('small',option.model+' Â· '+reasonText(option.status)));
      const usage=stage.usage_comparison;
      if(usage)why.append(node('small',usage.first_total+' â†’ '+usage.selected_total+(usage.metric==='provider_tokens'?' tokens':' money microunits')+' across '+usage.matched_inputs+' matched inputs'));
      if(stage.study_sha256){
        why.append(node('small','Study Â· '+stage.study_sha256),node('small','Audit Â· '+stage.audit_sha256));
        if(stage.step_scope_sha256)why.append(node('small','Step scope Â· '+stage.step_scope_sha256));
      }
      row.append(node('td',names[i]),selected,others,why);table.append(row);
    });
    scroll.append(table);
    const step=report.workflow_step;
    $('step-note').textContent=step?'Step Â· '+step.step_id:'No workflow revision supplied';
    $('step-report').replaceChildren(scroll);
    if(step){
      const revisions=node('details');revisions.append(node('summary','Workflow and skill revisions'),node('small','Workflow Â· '+step.workflow_revision),node('small','Skill Â· '+(step.skill_revision||'Not supplied')));
      $('step-report').append(revisions);
    }
  }
  $('step-run').addEventListener('input',clearSteps);
  $('step-form').addEventListener('submit',async event=>{
    event.preventDefault();clearSteps();
    const id=$('step-run').value.trim().toLowerCase(), read=stepRead;
    if(!connected||$('step-routing').hidden)return;
    if(!/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(id)){
      $('step-note').textContent='Enter a valid reasoning run ID.';return;
    }
    $('step-read').disabled=true;$('step-note').textContent='Reading saved choicesâ€¦';
    try{
      const result=await api('/v1/ui/checked-reasoning/'+id+'/routes',{},true);
      if(connected&&read===stepRead)stepChoices(result);
    }catch(error){
      if(read===stepRead)$('step-note').textContent='No report available. Check the run ID and workspace access.';
    }finally{if(read===stepRead)$('step-read').disabled=false;}
  });
  function localVariant(local) {
    const variant=local.variant, id=local.canonical_model;
    const tag=new RegExp('^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*){0,3}(?::[A-Za-z0-9][A-Za-z0-9._-]*)?$');
    const digest=/^[a-f0-9]{64}$/;
    if(!variant||local.provider!=='ollama'||local.verification!=='operator_configured_verify_on_use'||
        !['cpu','gpu'].includes(local.runner_device)||!['checkpoint','lora'].includes(variant.kind)||
        variant.backend!=='ollama'||typeof id!=='string'||id.length>250||!tag.test(id)||
        typeof variant.base_model!=='string'||variant.base_model.length>250||!tag.test(variant.base_model)||
        variant.base_model.toLowerCase()===id.toLowerCase()||
        ![variant.base_manifest_sha256,variant.artifact_sha256,variant.deployment_manifest_sha256,variant.identity_sha256]
          .every(value=>typeof value==='string'&&digest.test(value)))return null;
    return {kind:variant.kind,base:variant.base_model,identity:variant.identity_sha256,runner:local.runner_device};
  }
  function catalogueView(data) {
    $('step-routing').hidden=!['localhost','127.0.0.1','[::1]'].includes(location.hostname);
    routesView(data.automatic_routing);
    const providers=data.providers||[];
    const previous=$('provider').value;
    $('provider').replaceChildren(node('option','Select a provider'));
    $('provider').firstChild.value='';
    for(const provider of providers){const option=node('option',provider.label||provider.id);option.value=provider.id;if(provider.configured===false)option.textContent+=' Â· not configured';$('provider').append(option);}
    if(providers.some(p=>p.id===previous))$('provider').value=previous;
    models=[...(data.models||[])];
    const locals=(data.local_models||data.local||[]).filter(local=>local&&typeof local==='object');
    const aliases=new Set(locals.filter(local=>!Object.hasOwn(local,'variant')&&typeof local.canonical_model==='string')
                                 .map(local=>local.canonical_model.toLowerCase()));
    for(const local of locals){
      if(!Object.hasOwn(local,'variant')){models.push({...local,provider:'local',model:local.canonical_model});continue;}
      const variant=localVariant(local);
      if(!variant||aliases.has(local.canonical_model.toLowerCase()))continue;
      aliases.add(local.canonical_model.toLowerCase());
      models.push({provider:'local',model:local.canonical_model,localVariant:variant});
    }
    modelsView();
  }
  function modelsView() {
    $('models').replaceChildren(...models.map(model=>{
      const row=node('tr'),local=model.provider==='local',variant=model.localVariant;
      if(local&&variant){
        const identity=node('details',undefined,'variant-identity');
        identity.append(node('summary','Variant identity'),node('code',variant.identity));
        const capability=node('td',variant.kind==='lora'?'LoRA adapter':'Checkpoint');
        capability.append(node('small','Base: '+variant.base),identity);
        row.append(node('td','Ollama '+variant.runner.toUpperCase()),node('td',model.model),capability,
                   node('td','Operator-configured; verified on use, not independently qualified.'));
        return row;
      }
      const capability=model.text_generation===false?'non-text model':model.text_generation===true?'text generation':local?asText(model.roles||model.role||'local profile'):'text capability unverified';
      const eligibility=model.qualified===true?'qualified':local?'local profile; qualification required':model.text_generation===false?'unavailable for text jobs':model.generation_enabled===false?'not enabled by configuration':model.text_generation!==true?'capability verification required':'enabled; qualification required';
      row.append(node('td',model.provider||'â€”'),node('td',model.model||model.id||model.canonical_model||'â€”'),node('td',capability),node('td',eligibility));return row;
    }));
    const provider=$('provider').value;
    $('model-options').replaceChildren(...models.filter(m=>m.provider===provider&&m.text_generation!==false&&m.generation_enabled!==false).map(model=>{const option=node('option');option.value=model.model||model.id||model.canonical_model;return option;}));
  }
  $('connect-form').addEventListener('submit',async event=>{event.preventDefault();const supplied=$('token').value;disconnect();token=supplied;const current=generation;
    try{const data=await api('/v1/potbot/models');if(current!==generation)return;connected=true;$('token').value='';$('connection').textContent='Connectingâ€¦';catalogueView(data);await refresh();if(current===generation)stream();}catch(error){if(current===generation){disconnect();notice(error.message);}}});
  $('disconnect').addEventListener('click',()=>{disconnect();notice('');});
  $('refresh').addEventListener('click',refresh);
  $('state').addEventListener('change',()=>{pages=[];pageCursor=null;refresh();});
  $('next').addEventListener('click',()=>{if(nextCursor){pages.push(pageCursor);pageCursor=nextCursor;refresh();}});
  $('previous').addEventListener('click',()=>{if(pages.length){pageCursor=pages.pop();refresh();}});
  $('provider').addEventListener('change',modelsView);
  $('events-more').addEventListener('click',async()=>{if(!selected)return;const id=selected;try{const data=await api('/v1/jobs/'+encodeURIComponent(id)+'/events?limit=200&after='+eventCursor);if(id===selected){data.items.forEach(appendEvent);eventCursor=data.next_cursor;$('events-more').disabled=!data.has_more;}}catch(error){notice(error.message);}});
  $('cancel').addEventListener('click',async()=>{if(!selected)return;try{await api('/v1/jobs/'+encodeURIComponent(selected)+'/cancel',{method:'POST',body:JSON.stringify(envelope({}))});notice('Cancellation requested. A running call may need to finish reconciling its outcome.');refresh();}catch(error){notice(error.message);}});
  $('discover').addEventListener('click',async()=>{const provider=$('provider').value;if(!provider){notice('Select a provider first.');return;}$('discover').disabled=true;
    try{const data=await api('/v1/providers/'+encodeURIComponent(provider)+'/models/discover',{method:'POST',body:JSON.stringify(envelope({}))});models=models.filter(m=>m.provider!==provider).concat((data.models||[]).map(m=>({...m,provider})));modelsView();notice('Catalogue refreshed.');}catch(error){notice(error.message);}finally{$('discover').disabled=false;}});
  $('submit-form').addEventListener('submit',async event=>{event.preventDefault();const custom=$('advanced').value.trim();if(!custom&&!$('submit-form').reportValidity())return;$('submit').disabled=true;
    try{const payload=custom?JSON.parse(custom):{job_type:'model.generate',episode_id:$('episode').value.trim(),selected_models:[{provider:$('provider').value,model:$('model').value.trim(),role:$('role').value}],input:{prompt:$('prompt').value,max_output_tokens:Number($('output-limit').value)}};
      const job=await api('/v1/jobs',{method:'POST',body:JSON.stringify(envelope(payload))});pageCursor=null;pages=[];$('state').value='';notice('Job added to the queue.');await refresh();await selectJob(job.id);
    }catch(error){notice(error.message);}finally{$('submit').disabled=false;}});
  window.addEventListener('pagehide',disconnect);
})();
"""
