const loopbackHosts = new Set(['localhost','127.0.0.1','::1']);
const isProxiedWorkspace = ['/workspace','/workspace/'].includes(location.pathname);
const defaultApiBase = isProxiedWorkspace ? location.origin : loopbackHosts.has(location.hostname.toLowerCase())
  ? `${location.protocol}//${location.hostname}:8001`
  : location.origin;
const storedApiBase = localStorage.getItem('buniveraKnowledgeApi');
let storedApiHost = '';
try { storedApiHost = new URL(storedApiBase).hostname.toLowerCase(); } catch {}
const API = isProxiedWorkspace ? location.origin : storedApiBase && (!loopbackHosts.has(location.hostname.toLowerCase()) || storedApiHost === location.hostname.toLowerCase())
  ? storedApiBase : defaultApiBase;
const $ = (id) => document.getElementById(id);
let csrfToken = sessionStorage.getItem('buniveraCsrfToken') || '';
sessionStorage.removeItem('buniveraCustomerKey');
$('apiBase').value = API;
$('apiKey').value = '';
$('apiBase').readOnly = isProxiedWorkspace;
let tenderId = null;
let currentRole = null;
let currentDossierEstimate = null;
let itemNextCursor = null;
let itemLoadedCount = 0;

function notice(message, error = false) {
  $('notice').textContent = message;
  $('notice').classList.toggle('error', error);
}
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function money(value, currency = 'MAD') {
  return value == null ? '—' : `${new Intl.NumberFormat('fr-FR',{maximumFractionDigits:2}).format(Number(value))} ${currency}`;
}
function clearWorkspaceState() {
  currentRole = null; currentDossierEstimate = null; tenderId = null; csrfToken = '';
  sessionStorage.removeItem('buniveraCsrfToken');
  $('connection').textContent='Not connected'; $('connection').classList.remove('ok');
  $('connectForm').classList.remove('hidden');
  $('connectorControls').classList.add('hidden'); $('trustPolicyControls').classList.add('hidden'); $('signOut').classList.add('hidden');
  $('items').innerHTML='<tr><td colspan="5" class="empty">Sign in to see private knowledge.</td></tr>';
  $('itemCount').textContent='0 total'; $('loadMoreItems').classList.add('hidden'); itemNextCursor=null; itemLoadedCount=0;
  $('members').innerHTML=''; $('syncRuns').innerHTML='<p class="empty">No connector synchronization runs.</p>';
  $('syncRunCount').textContent='0'; $('savedConnectors').innerHTML='<p class="empty">No saved connections.</p>'; $('estimateSummary').classList.add('hidden'); $('requirementEvidence').innerHTML='';
  $('trustPolicyHistory').innerHTML='<p class="empty">No trust decisions recorded.</p>';
  $('estimateVersions').innerHTML=''; $('estimateVersions').classList.add('hidden'); $('saveEstimateVersion').classList.add('hidden');
  $('estimateLines').innerHTML='<tr><td colspan="6" class="empty">Sign in to analyze a tender.</td></tr>';
  $('export').classList.add('hidden'); $('export').removeAttribute('href'); $('newKey').textContent=''; $('newKey').classList.add('hidden');
  for (const id of ['knowledgeForm','tenderForm','odooForm','restForm','sqlForm']) if ($(id)) $(id).reset();
  $('mappingPanel').classList.add('hidden'); knowledgePreview=null;
  sessionStorage.removeItem('buniveraCurrentDossier');
  for (const id of ['odooApiKey','restToken','sqlDsn']) if ($(id)) $(id).value='';
}
async function api(path, options = {}) {
  const apiBase = resolveCustomerApiBase($('apiBase').value);
  const headers = new Headers(options.headers || {});
  const method = (options.method || 'GET').toUpperCase();
  if (csrfToken && !['GET','HEAD','OPTIONS'].includes(method)) headers.set('X-CSRF-Token', csrfToken);
  const response = await fetch(`${apiBase}/api/v1/customer-knowledge${path}`, {...options, headers, credentials:'include'});
  if (response.status === 401) clearWorkspaceState();
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try { const body = await response.json(); const detail=body.detail; message=(detail && typeof detail==='object' ? detail.message : detail) || message; } catch {}
    const error = new Error(message); error.status = response.status; throw error;
  }
  return response;
}
async function connect() {
  try {
    const me = await (await api('/auth/session')).json();
    csrfToken = me.csrf_token;
    sessionStorage.setItem('buniveraCsrfToken', csrfToken);
    currentRole = me.role;
    $('connection').textContent = `${me.display_name} · ${me.role}`;
    $('connection').classList.add('ok');
    $('connectForm').classList.add('hidden');
    $('signOut').classList.remove('hidden');
    localStorage.setItem('buniveraKnowledgeApi', resolveCustomerApiBase($('apiBase').value));
    await refreshItems();
    await restoreCurrentDossier();
    const canIntegrate=['owner','admin','integrator'].includes(currentRole);
    const canManageTrust=['owner','admin','reviewer'].includes(currentRole);
    $('connectorControls').classList.toggle('hidden',!canIntegrate);
    $('trustPolicyControls').classList.toggle('hidden',!canManageTrust);
    if(canIntegrate) await Promise.all([refreshSyncRuns(),refreshSavedConnectors()]);
    if(canManageTrust) await refreshTrustPolicyHistory();
    notice('Connected to your private workspace.');
  } catch (error) {
    const unauthorized=error.status===401||error.message.startsWith('401');
    $('connection').textContent = unauthorized ? 'Not connected' : 'Connection failed';
    $('connection').classList.remove('ok');
    $('signOut').classList.add('hidden');
    $('connectForm').classList.remove('hidden');
    if (unauthorized) clearWorkspaceState();
    notice(unauthorized ? 'Enter your personal access key to start a workspace session.' : error.message, !unauthorized);
  }
}
$('connectForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    const apiBase = resolveCustomerApiBase($('apiBase').value);
    const response = await fetch(`${apiBase}/api/v1/customer-knowledge/auth/session`, {
      method:'POST', credentials:'include', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({api_key:$('apiKey').value.trim()}),
    });
    if (!response.ok) {
      const body=await response.json().catch(()=>({}));
      const detail=body.detail; throw new Error((detail&&typeof detail==='object'?detail.message:detail)||`${response.status} ${response.statusText}`);
    }
    $('apiKey').value='';
    localStorage.setItem('buniveraKnowledgeApi',apiBase);
    const session=await response.json(); csrfToken=session.csrf_token;
    sessionStorage.setItem('buniveraCsrfToken',csrfToken);
    await connect();
    await refreshMembers().catch(()=>{});
  } catch(error) { notice(error.message,true); }
});
$('signOut').addEventListener('click',async()=>{
  try { await api('/auth/session',{method:'DELETE'}); }
  catch(error) { notice(error.message,true); return; }
  clearWorkspaceState();
  $('connection').textContent='Not connected'; $('connection').classList.remove('ok'); $('signOut').classList.add('hidden');
  $('connectorControls').classList.add('hidden'); notice('Signed out of the private workspace.');
});
async function refreshItems({append=false}={}) {
  if (!append) { itemNextCursor=null; itemLoadedCount=0; }
  if (append && !itemNextCursor) return;
  const params=new URLSearchParams({limit:'100'});
  if (append) params.set('cursor',itemNextCursor);
  const response = await api(`/items?${params.toString()}`);
  const data = await response.json();
  itemNextCursor=data.next_cursor||null;
  itemLoadedCount+=data.items.length;
  $('itemCount').textContent = itemNextCursor ? `${itemLoadedCount} shown` : `${itemLoadedCount} total`;
  $('loadMoreItems').classList.toggle('hidden',!itemNextCursor);
  const rowsHtml=data.items.map((item) => `<tr><td>${esc(item.designation)}<span class="subtle">${esc(item.kind)} · ${esc(item.source_name)} · row ${esc(item.source_row)}</span><span class="subtle">${esc(JSON.stringify(item.specifications||{}))}</span>${item.customer_aliases?.length ? `<span class="subtle">Validated aliases: ${esc(item.customer_aliases.join(' · '))}</span>` : ''}</td><td>${esc(item.supplier_name || '—')}<span class="subtle">${esc(item.external_ref || '')}</span></td><td>${money(item.price_ht,item.currency)}${item.discount_pct ? `<span class="subtle">List ${money(item.list_price_ht,item.currency)} · ${esc(item.discount_pct)}% off</span>` : ''}</td><td><span class="badge ${item.approval_status==='approved'?'approved':''}">${esc(item.approval_status)}</span>${item.approval_source==='source_policy'?'<span class="subtle">Approved by source trust policy</span>':''}<span class="subtle">Valid until ${esc(item.valid_until || '—')}</span>${item.approval_reason?`<span class="subtle">Review basis: ${esc(item.approval_reason)}</span>`:''}</td><td><button class="secondary add-alias" data-id="${esc(item.item_id)}">Add validated alias</button>${item.approval_status==='pending'&&item.price_ht!=null ? `<button class="secondary approve" data-id="${esc(item.item_id)}">Approve</button>` : ''}</td></tr>`).join('');
  if (rowsHtml) $('items').innerHTML=append ? $('items').innerHTML+rowsHtml : rowsHtml;
  else if (!append) $('items').innerHTML='<tr><td colspan="5" class="empty">No customer knowledge imported yet.</td></tr>';
  document.querySelectorAll('.add-alias').forEach((button) => button.addEventListener('click', async () => {
    const alias = prompt('Customer-specific wording that identifies this exact catalogue item:');
    if (!alias) return;
    const reason = prompt('Why has a reviewer validated this alias against the source item?');
    if (!reason) return;
    try {
      await api(`/items/${encodeURIComponent(button.dataset.id)}/aliases`, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({alias,reason})});
      await refreshItems(); notice('Validated alias saved for this organization.');
    } catch (error) { notice(error.message,true); }
  }));
  document.querySelectorAll('.approve').forEach((button) => button.addEventListener('click', async () => {
    const reason = prompt('Confirm source rights, HT basis, technical fit and validity:');
    if (!reason) return;
    try {
      await api(`/items/${encodeURIComponent(button.dataset.id)}/approve`, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({reason})});
      await refreshItems(); notice('Price approved for customer-specific matching.');
    } catch (error) { notice(error.message,true); }
  }));
}
$('loadMoreItems').addEventListener('click',async()=>{
  $('loadMoreItems').disabled=true;
  try { await refreshItems({append:true}); }
  catch(error) { notice(error.message,true); }
  finally { $('loadMoreItems').disabled=false; }
});
async function refreshMembers() {
  const response = await api('/members');
  const data = await response.json();
  $('members').innerHTML = data.items.map((member)=>`<div class="member-row"><span><strong>${esc(member.display_name)}</strong><span class="subtle">${esc(member.email || '')} · ${esc(member.membership_status)}</span></span><span class="badge">${esc(member.role)}</span></div>`).join('') || '<p class="muted">No members listed.</p>';
}
$('refreshMembers').addEventListener('click',()=>refreshMembers().catch((error)=>notice(error.message,true)));
$('memberForm').addEventListener('submit',async(event)=>{
  event.preventDefault();
  const body={email:$('memberEmail').value,display_name:$('memberName').value,role:$('memberRole').value,key_name:$('memberKeyName').value};
  try {
    const result=await(await api('/members',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();
    $('newKey').textContent=`${result.member.email} — ${result.member.role} — key (shown once): ${result.api_key}`;
    $('newKey').classList.remove('hidden');
    $('memberForm').reset(); $('memberKeyName').value='workspace access';
    await refreshMembers(); notice('Member added. Copy the key now and share it securely.');
  } catch(error){notice(error.message,true);}
});
const knowledgeFields = {
  designation:'Designation', external_ref:'Product reference', unit:'Unit', quantity:'Quantity',
  price_ht:'Unit price HT', discount_pct:'Discount %', currency:'Currency', supplier_name:'Supplier',
  specifications:'Technical specifications', source_url:'Source URL', valid_until:'Price valid until',
};
let knowledgePreview = null;
function renderKnowledgePreview(preview) {
  knowledgePreview = preview;
  $('mappingRowCount').textContent = `${preview.row_count} data rows`;
  $('fieldMapControls').innerHTML = Object.entries(knowledgeFields).map(([field,label]) => {
    const selected = preview.suggested_mapping[field] || '';
    return `<label>${esc(label)}${field==='designation'?' · required':''}<select data-map-field="${esc(field)}"><option value="">Not mapped</option>${preview.headers.map((header)=>`<option value="${esc(header)}" ${header===selected?'selected':''}>${esc(header)}</option>`).join('')}</select></label>`;
  }).join('');
  const rows = preview.sample_rows || [];
  $('mappingSample').innerHTML = rows.length ? `<strong>Source preview</strong><div class="table-wrap"><table><thead><tr>${preview.headers.map((header)=>`<th>${esc(header)}</th>`).join('')}</tr></thead><tbody>${rows.map((row)=>`<tr>${preview.headers.map((_header,index)=>`<td>${esc(row[index] ?? '')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>` : '<p class="muted">No data rows found.</p>';
  $('mappingPanel').classList.remove('hidden');
}
async function previewKnowledgeFile() {
  const file = $('knowledgeFile').files[0];
  knowledgePreview = null;
  $('mappingPanel').classList.add('hidden');
  if (!file) return;
  const form = new FormData(); form.set('file',file); form.set('kind',$('kind').value);
  try {
    const response = await api('/imports/tabular/preview',{method:'POST',body:form});
    renderKnowledgePreview(await response.json());
  } catch(error) { notice(`Could not inspect this file: ${error.message}`,true); }
}
$('knowledgeFile').addEventListener('change',previewKnowledgeFile);
$('kind').addEventListener('change',()=>{if ($('knowledgeFile').files[0]) previewKnowledgeFile();});
$('knowledgeForm').addEventListener('submit', async (event) => {
  event.preventDefault(); const file = $('knowledgeFile').files[0]; if (!file || !knowledgePreview) return;
  const fieldMap = Object.fromEntries([...document.querySelectorAll('[data-map-field]')]
    .map((select)=>[select.dataset.mapField,select.value]).filter(([,column])=>column));
  if (!fieldMap.designation) { notice('Map a source column to Designation before importing.',true); return; }
  const form = new FormData(); form.set('file',file); form.set('kind',$('kind').value); form.set('field_map',JSON.stringify(fieldMap));
  if ($('supplierName').value) form.set('supplier_name',$('supplierName').value);
  if ($('sourceUrl').value) form.set('source_url',$('sourceUrl').value);
  try {
    const response = await api('/imports/tabular',{method:'POST',body:form}); const result = await response.json();
    await refreshItems(); notice(`${result.status}: ${result.rows_imported} rows imported, ${result.rows_rejected} rejected.`);
    $('knowledgeFile').value=''; knowledgePreview=null; $('mappingPanel').classList.add('hidden');
  } catch(error) { notice(error.message,true); }
});
$('refreshKnowledge').addEventListener('click', () => refreshItems().catch((error)=>notice(error.message,true)));
function renderDossierEstimate(estimate) {
  currentDossierEstimate=estimate;
  const relationships=estimate.relationships || {};
  $('estimateSummary').innerHTML = `<div><span>Documents</span><strong>${estimate.documents.length}</strong></div><div><span>Requirements</span><strong>${estimate.requirement_count}</strong></div><div><span>Automatically priced BOQ</span><strong>${estimate.auto_priced_lines}/${estimate.eligible_lines}</strong></div><div><span>Unresolved</span><strong>${estimate.unresolved_lines}</strong></div><div><span>Cross-file duplicate candidates</span><strong>${relationships.duplicate_candidates?.length || 0}</strong></div><div><span>Quantity/unit conflicts</span><strong>${relationships.quantity_unit_conflicts?.length || 0}</strong></div><div><span>Priced subtotal</span><strong>${money(estimate.subtotal_priced_ht,estimate.currency)}</strong></div>`;
  $('estimateSummary').classList.remove('hidden');
  $('saveEstimateVersion').classList.toggle('hidden',!['owner','admin','estimator'].includes(currentRole));
  const requirements=estimate.requirements || [], links=relationships.requirement_to_boq_candidates || [], conflicts=relationships.quantity_unit_conflicts || [], documents=estimate.documents || [];
  $('requirementEvidence').innerHTML = `${documents.length?`<h3>Original source documents</h3>${documents.map((doc)=>`<article class="evidence-item source-item"><strong>${esc(doc.document_type)} · ${esc(doc.source_name)}</strong><span class="subtle">${esc(doc.line_count)} BOQ rows · ${esc(doc.requirement_count)} requirements · SHA-256 ${esc(doc.source_sha256)}</span><button class="secondary source-download" data-document-id="${esc(doc.document_id)}" data-filename="${esc(doc.source_name)}">Download original</button></article>`).join('')}`:''}<h3>Extracted requirements and evidence</h3>${requirements.length ? requirements.slice(0,100).map((item)=>{const meta=item.metadata||{};return `<article class="evidence-item"><strong>${esc(item.designation)}</strong><span class="subtle">${esc(meta.document_type||'document')} · ${esc(meta.source_file||'source')}${meta.source_page?` · page ${esc(meta.source_page)}`:''}${meta.row_no?` · row ${esc(meta.row_no)}`:''}</span><p>${esc(meta.evidence_text||meta.source_evidence||item.designation)}</p></article>`}).join('') : '<p class="muted">No source-grounded narrative requirements were extracted.</p>'}${links.length?`<h3>Candidate requirement to BOQ links</h3>${links.slice(0,100).map((link)=>`<article class="evidence-item"><strong>${esc(link.requirement_source?.evidence_text||'Requirement')}</strong><span class="subtle">Candidate relation · score ${esc(link.score)} · source ${esc(link.line_source?.source_file||'BOQ')} row ${esc(link.line_source?.source_row||'—')} · review required</span></article>`).join('')}`:''}${conflicts.length?`<h3>Cross-file conflicts · review required</h3>${conflicts.map((conflict)=>`<article class="evidence-item conflict"><strong>${esc(conflict.normalized_designation)}</strong><span class="subtle">Different ${esc(conflict.conflict_fields.join(' / '))} values</span>${conflict.values.map((value)=>`<p>${esc(value.source_name)} · ${esc(value.quantity??'—')} ${esc(value.unit??'')}</p>`).join('')}</article>`).join('')}`:''}`;
  const canCorrect=['owner','admin','estimator'].includes(currentRole), canReview=['owner','admin','reviewer'].includes(currentRole);
  $('estimateLines').innerHTML = estimate.lines.map((line)=>`<tr><td>${esc(line.designation)}<span class="subtle">${esc(line.status)} ${esc(line.reason || '')}</span></td><td>${esc(line.quantity ?? '—')} ${esc(line.unit ?? '')}</td><td>${money(line.unit_price_ht,estimate.currency)}</td><td>${money(line.total_ht,estimate.currency)}</td><td>${esc(line.source_reference || '')}${line.price_source ? `<span class="subtle">${esc(line.price_source)} row ${esc(line.price_source_row)}</span>` : ''}</td><td><span class="badge">${esc(line.correction_status||'extracted')}${line.correction_revision?` · r${esc(line.correction_revision)}`:''}</span>${line.line_key&&canCorrect?`<button class="secondary correct-line" data-line-key="${esc(line.line_key)}">Correct</button>`:''}${line.correction_revision?`<button class="secondary history-line" data-line-key="${esc(line.line_key)}">History</button>`:''}${line.correction_status==='pending'&&canReview?`<button class="secondary review-line" data-action="approve" data-line-key="${esc(line.line_key)}">Approve</button><button class="secondary review-line" data-action="reject" data-line-key="${esc(line.line_key)}">Reject</button>`:''}</td></tr>`).join('') || '<tr><td colspan="6" class="empty">No BOQ lines found; review the source-grounded requirements.</td></tr>';
  $('export').href = `${$('apiBase').value.replace(/\/+$/,'')}/api/v1/customer-knowledge/dossiers/${encodeURIComponent(tenderId)}/estimate.xlsx`;
  $('export').classList.remove('hidden');
  $('export').onclick = async (click) => { click.preventDefault(); try { const fileResponse=await api(`/dossiers/${encodeURIComponent(tenderId)}/estimate.xlsx`); const blob=await fileResponse.blob(); const url=URL.createObjectURL(blob); const a=document.createElement('a'); a.href=url; a.download='bunivera-preliminary-estimate.xlsx'; a.click(); setTimeout(()=>URL.revokeObjectURL(url),1000); } catch(error) { notice(error.message,true); } };
}

async function refreshEstimateVersions() {
  if (!tenderId) return [];
  const response=await api(`/dossiers/${encodeURIComponent(tenderId)}/estimate/snapshots`);
  const items=(await response.json()).items||[];
  const host=$('estimateVersions');
  host.classList.toggle('hidden',items.length===0);
  host.innerHTML=items.length?`<h3>Saved estimate versions</h3>${items.map((item)=>`<article class="evidence-item"><strong>Version ${esc(item.version)} · ${money(item.subtotal_priced_ht,item.currency)} priced subtotal</strong><span class="subtle">${esc(item.created_at)} · ${esc(item.auto_priced_lines)} automatically priced · ${esc(item.unresolved_lines)} unresolved · saved by ${esc(item.created_by_name||'workspace member')}</span><div><button class="secondary snapshot-view" data-version="${esc(item.version)}">Open saved version</button> <button class="secondary snapshot-export" data-version="${esc(item.version)}">Export this version</button></div></article>`).join('')}`:'<p class="muted">No saved estimate versions yet.</p>';
  host.querySelectorAll('.snapshot-view').forEach((button)=>button.addEventListener('click',async()=>{
    try {const saved=await(await api(`/dossiers/${encodeURIComponent(tenderId)}/estimate/snapshots/${button.dataset.version}`)).json();renderDossierEstimate(saved.estimate);notice(`Opened immutable estimate version ${saved.version}.`);} catch(error){notice(error.message,true);}
  }));
  host.querySelectorAll('.snapshot-export').forEach((button)=>button.addEventListener('click',async()=>{
    try {const response=await api(`/dossiers/${encodeURIComponent(tenderId)}/estimate/snapshots/${button.dataset.version}.xlsx`);const blob=await response.blob();const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=`bunivera-estimate-v${button.dataset.version}.xlsx`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);} catch(error){notice(error.message,true);}
  }));
  return items;
}

async function saveEstimateVersion() {
  if (!tenderId) return;
  const saved=await(await api(`/dossiers/${encodeURIComponent(tenderId)}/estimate/snapshots`,{method:'POST'})).json();
  renderDossierEstimate(saved.estimate);
  await refreshEstimateVersions();
  notice(`Saved estimate version ${saved.version}; source and price provenance are retained.`);
}

async function restoreCurrentDossier() {
  const savedId=sessionStorage.getItem('buniveraCurrentDossier');
  if (!savedId) return;
  try {
    const dossier=await(await api(`/dossiers/${encodeURIComponent(savedId)}`)).json();
    tenderId=dossier.dossier_id;
    const versions=await refreshEstimateVersions();
    if (versions.length) {
      const saved=await(await api(`/dossiers/${encodeURIComponent(tenderId)}/estimate/snapshots/${versions[0].version}`)).json();
      renderDossierEstimate(saved.estimate);
    } else {
      const estimate=await(await api(`/dossiers/${encodeURIComponent(tenderId)}/estimate`)).json();
      renderDossierEstimate(estimate);
    }
  } catch(error) {
    if (error.status===404) sessionStorage.removeItem('buniveraCurrentDossier');
    else throw error;
  }
}

$('saveEstimateVersion').addEventListener('click',()=>saveEstimateVersion().catch((error)=>notice(error.message,true)));
$('tenderForm').addEventListener('submit', async (event) => {
  event.preventDefault(); const files = [...$('tenderFile').files]; if (!files.length) return;
  if (files.length > 25) { notice('A dossier can contain at most 25 source documents.',true); return; }
  try {
    const created = await api('/dossiers',{method:'POST',body:JSON.stringify({name:$('dossierName').value.trim()})});
    const dossier = await created.json(); tenderId = dossier.dossier_id;
    sessionStorage.setItem('buniveraCurrentDossier',tenderId);
    const uploadResults = []; const uploadFailures = [];
    for (let index=0; index<files.length; index+=1) {
      const file=files[index]; notice(`Processing ${index+1}/${files.length}: ${file.name}`);
      const form=new FormData(); form.set('file',file);
      try {
        const response=await api(`/dossiers/${encodeURIComponent(tenderId)}/documents`,{method:'POST',body:form});
        const result=await response.json(); uploadResults.push(result);
      } catch(error) { uploadFailures.push(`${file.name}: ${error.message}`); }
    }
    const saved = await (await api(`/dossiers/${encodeURIComponent(tenderId)}/estimate/snapshots`,{method:'POST'})).json();
    renderDossierEstimate(saved.estimate); await refreshEstimateVersions();
    $('tenderFile').value='';
    const failureText=uploadFailures.length ? ` ${uploadFailures.length} failed: ${uploadFailures.join(' | ')}` : '';
    notice(`${uploadResults.length} of ${files.length} dossier files processed. Preliminary estimate is ready; review cross-document flags.${failureText}`,uploadFailures.length>0);
  } catch(error) { notice(error.message,true); }
});
$('estimateLines').addEventListener('click',async(event)=>{
  const edit=event.target.closest('.correct-line');
  const review=event.target.closest('.review-line');
  const historyButton=event.target.closest('.history-line');
  try {
    if(edit){
      const line=currentDossierEstimate?.lines.find((item)=>item.line_key===edit.dataset.lineKey); if(!line)return;
      const designation=prompt('Correct the BOQ description:',line.designation); if(designation===null)return;
      const quantity=prompt('Correct the quantity (leave blank to mark missing):',line.quantity??''); if(quantity===null)return;
      const unit=prompt('Correct the unit (leave blank to mark missing):',line.unit??''); if(unit===null)return;
      const reason=prompt('Why is this source value being corrected?'); if(!reason)return;
      const body={designation,quantity:quantity.trim()?quantity.trim():null,unit:unit.trim()?unit.trim():null,reason};
      await api(`/dossiers/${encodeURIComponent(tenderId)}/lines/${encodeURIComponent(line.line_key)}/corrections`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      notice('Correction saved as a new pending revision. The preliminary estimate is recalculating.');
    } else if(review){
      const reason=prompt(`${review.dataset.action==='approve'?'Approve':'Reject'} this correction. Add a review note:`); if(!reason)return;
      await api(`/dossiers/${encodeURIComponent(tenderId)}/lines/${encodeURIComponent(review.dataset.lineKey)}/corrections/review`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:review.dataset.action,reason})});
      notice(`Correction ${review.dataset.action}d and recorded in revision history.`);
    } else if(historyButton){
      const response=await api(`/dossiers/${encodeURIComponent(tenderId)}/lines/${encodeURIComponent(historyButton.dataset.lineKey)}/corrections`);
      const history=(await response.json()).items;
      alert(history.map((item)=>`Revision ${item.revision} · ${item.status}\n${item.reason}\n${JSON.stringify(item.previous_values)} → ${JSON.stringify(item.corrected_values)}`).join('\n\n'));
      return;
    } else return;
    const saved=await(await api(`/dossiers/${encodeURIComponent(tenderId)}/estimate/snapshots`,{method:'POST'})).json();renderDossierEstimate(saved.estimate);await refreshEstimateVersions();
  } catch(error){notice(error.message,true);}
});
$("requirementEvidence").addEventListener('click',async(event)=>{
  const button=event.target.closest('.source-download'); if(!button)return;
  try {
    const response=await api(`/dossiers/${encodeURIComponent(tenderId)}/documents/${encodeURIComponent(button.dataset.documentId)}/source`);
    const blob=await response.blob(); const url=URL.createObjectURL(blob); const anchor=document.createElement('a');
    anchor.href=url; anchor.download=button.dataset.filename||'tender-source'; anchor.click(); setTimeout(()=>URL.revokeObjectURL(url),1000);
  } catch(error) { notice(error.message,true); }
});
connect().then(()=>refreshMembers().catch(()=>{}));

function odooPayload() {
  return {
    connector_key:$('odooConnectorKey').value.trim(),
    base_url:$('odooUrl').value.trim(),
    database:$('odooDatabase').value.trim(),
    username:$('odooUsername').value.trim(),
    api_key:$('odooApiKey').value,
    limit:Number($('odooLimit').value||500),
  };
}
async function testOdoo() {
  if(!$('odooForm').reportValidity()) return;
  $('connectorNotice').textContent='Testing read-only Odoo access…';
  try {
    const response=await api('/connectors/odoo/test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(odooPayload())});
    const result=await response.json();
    $('connectorNotice').textContent=`${result.status}: authenticated read-only access verified.`;
    $('connectorNotice').classList.remove('error');
  } catch(error) {
    $('connectorNotice').textContent=error.message;
    $('connectorNotice').classList.add('error');
  }
}
$('testOdoo').addEventListener('click',testOdoo);
$('saveOdoo').addEventListener('click',async()=>{
  if(!$('odooForm').reportValidity()) return;
  await saveConnectorCredentials('odoo',odooPayload(),'odooApiKey');
});
$('syncSavedOdoo').addEventListener('click',()=>syncSavedConnector('odoo',$('odooConnectorKey').value.trim()));
$('odooForm').addEventListener('submit',async(event)=>{
  event.preventDefault();
  $('syncOdoo').disabled=true;
  $('connectorNotice').textContent='Synchronizing approved Odoo vendor prices…';
  try {
    const response=await api('/connectors/odoo/sync',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(odooPayload())});
    const result=await response.json();
    $('odooApiKey').value='';
      const streams=result.stream_status?` Products ${result.stream_status.products||'—'}; supplier prices ${result.stream_status.vendor_prices||'—'}; purchase history ${result.stream_status.purchase_history||'—'}.`:'';
      $('connectorNotice').textContent=`${result.status}: ${result.rows_imported||0} rows imported; incremental cursor saved.${streams}`;
    $('connectorNotice').classList.remove('error');
    await Promise.all([refreshItems(),refreshSyncRuns()]);
  } catch(error) {
    $('connectorNotice').textContent=error.message;
    $('connectorNotice').classList.add('error');
  } finally { $('syncOdoo').disabled=false; }
});
async function refreshSyncRuns() {
  try {
    const response=await api('/sync-runs');
    const data=await response.json();
    $('syncRunCount').textContent=data.items.length;
    const connectorRuns=data.items.filter((run)=>['odoo','rest','sql'].includes(run.connector_type));
    $('syncRuns').innerHTML=connectorRuns.length?connectorRuns.map((run)=>`<div class="member-row"><span><strong>${esc(run.connector_type)} · ${esc(run.status)}</strong><span class="subtle">${esc(run.connector_key||run.source_id||'connector')} · ${esc(run.rows_imported)} imported / ${esc(run.rows_rejected)} rejected · ${esc(run.created_at)}</span></span><span class="badge">${esc(run.rows_seen)} seen</span></div>`).join(''):'<p class="empty">No connector synchronization runs.</p>';
  } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
}
$('refreshSyncRuns').addEventListener('click',refreshSyncRuns);
async function refreshSavedConnectors() {
  try {
    const data=await(await api('/connectors/credentials')).json();
    $('savedConnectors').innerHTML=data.items.length?data.items.map((item)=>`<div class="member-row connector-schedule-row"><span><strong>${esc(item.connector_type)} · ${esc(item.connector_key)}</strong><span class="subtle">Encrypted on this server · updated ${esc(item.updated_at)} · by ${esc(item.created_by)}</span></span><label class="schedule-control">Auto-sync<select class="connector-sync-interval" data-type="${esc(item.connector_type)}" data-key="${esc(item.connector_key)}"><option value="" ${item.auto_sync_minutes==null?'selected':''}>Off</option><option value="15" ${item.auto_sync_minutes===15?'selected':''}>Every 15 min</option><option value="30" ${item.auto_sync_minutes===30?'selected':''}>Every 30 min</option><option value="60" ${item.auto_sync_minutes===60?'selected':''}>Hourly</option><option value="360" ${item.auto_sync_minutes===360?'selected':''}>Every 6 hours</option><option value="1440" ${item.auto_sync_minutes===1440?'selected':''}>Daily</option></select></label><button class="secondary save-connector-schedule" data-type="${esc(item.connector_type)}" data-key="${esc(item.connector_key)}">Save schedule</button><button class="secondary delete-saved-connector" data-type="${esc(item.connector_type)}" data-key="${esc(item.connector_key)}">Delete</button></div>`).join(''):'<p class="empty">No saved connections.</p>';
    document.querySelectorAll('.save-connector-schedule').forEach((button)=>button.addEventListener('click',async()=>{
      const select=document.querySelector(`.connector-sync-interval[data-type="${CSS.escape(button.dataset.type)}"][data-key="${CSS.escape(button.dataset.key)}"]`);
      try {
        const interval=select.value?Number(select.value):null;
        await api(`/connectors/${encodeURIComponent(button.dataset.type)}/${encodeURIComponent(button.dataset.key)}/schedule`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({interval_minutes:interval})});
        await refreshSavedConnectors();
        $('connectorNotice').textContent=interval?`Incremental sync scheduled every ${interval} minute${interval===1?'':'s'}.`:'Automatic sync disabled.';
        $('connectorNotice').classList.remove('error');
      } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
    }));
    document.querySelectorAll('.delete-saved-connector').forEach((button)=>button.addEventListener('click',async()=>{
      if(!confirm(`Delete saved ${button.dataset.type} credentials for ${button.dataset.key}?`)) return;
      try { await api(`/connectors/${encodeURIComponent(button.dataset.type)}/${encodeURIComponent(button.dataset.key)}/credentials`,{method:'DELETE'}); await refreshSavedConnectors(); notice('Saved connection deleted.'); }
      catch(error) { notice(error.message,true); }
    }));
  } catch(error) { $('savedConnectors').innerHTML=`<p class="error">${esc(error.message)}</p>`; }
}
async function refreshTrustPolicyHistory() {
  try {
    const data=await(await api('/connectors/trust-policies')).json();
    $('trustPolicyHistory').innerHTML=data.items.length?data.items.map((item)=>`<div class="member-row"><span><strong>${esc(item.action==='trust'?'Trusted':'Revoked')} · ${esc(item.connector_type)} / ${esc(item.connector_key)} · ${esc(item.knowledge_kind)}</strong><span class="subtle">${esc(item.reason)} · by ${esc(item.actor_id)} · ${esc(item.created_at)}</span></span><span class="badge">${esc(item.action)}</span></div>`).join(''):'<p class="empty">No trust decisions recorded.</p>';
  } catch(error) { $('trustPolicyHistory').innerHTML=`<p class="error">${esc(error.message)}</p>`; }
}
$('refreshTrustPolicies').addEventListener('click',refreshTrustPolicyHistory);
$('trustPolicyForm').addEventListener('submit',async(event)=>{
  event.preventDefault();
  const connectorType=$('trustConnectorType').value;
  const connectorKey=$('trustConnectorKey').value.trim();
  const action=$('trustAction').value;
  try {
    const result=await(await api(`/connectors/${encodeURIComponent(connectorType)}/${encodeURIComponent(connectorKey)}/trust-policy`,{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action,knowledge_kind:$('trustKnowledgeKind').value,reason:$('trustReason').value}),
    })).json();
    await Promise.all([refreshTrustPolicyHistory(),refreshItems()]);
    $('connectorNotice').textContent=`Trust decision recorded; ${result.affected_items} current rows ${action==='trust'?'qualified for source-policy approval':'returned to pending'}.`;
    $('connectorNotice').classList.remove('error');
  } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
});
async function saveConnectorCredentials(type,payload,secretFieldId) {
  $('connectorNotice').textContent=`Testing ${type.toUpperCase()} and saving encrypted credentials…`;
  try {
    const key=payload.connector_key;
    await(await api(`/connectors/${type}/${encodeURIComponent(key)}/credentials`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})).json();
    if(secretFieldId) $(secretFieldId).value='';
    await refreshSavedConnectors();
    $('connectorNotice').textContent=`${type.toUpperCase()} connection tested; credentials saved encrypted on this server.`;
    $('connectorNotice').classList.remove('error');
  } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
}
async function syncSavedConnector(type,key) {
  if(!key) { notice('Enter the saved connector label first.',true); return; }
  $('connectorNotice').textContent=`Synchronizing saved ${type.toUpperCase()} connection…`;
  try {
    const result=await(await api(`/connectors/${type}/${encodeURIComponent(key)}/sync-saved`,{method:'POST'})).json();
    $('connectorNotice').textContent=`${result.status}: ${result.rows_imported||0} rows imported using the saved connection.`;
    $('connectorNotice').classList.remove('error');
    await Promise.all([refreshItems(),refreshSyncRuns()]);
  } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
}

function mapFromField(id) {
  const value=JSON.parse($(id).value);
  if(!value||Array.isArray(value)||typeof value!=='object') throw new Error('Field map must be a JSON object.');
  return value;
}
async function connectorRequest(type,action,payload,secretFieldId=null) {
  $('connectorNotice').textContent=action==='test'?'Testing read-only connection…':'Synchronizing tenant data…';
  $('connectorNotice').classList.remove('error');
  try {
    const response=await api(`/connectors/${type}/${action}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const result=await response.json();
    if(action==='sync'&&secretFieldId) $(secretFieldId).value='';
    $('connectorNotice').textContent=action==='test'
      ? `${type.toUpperCase()} read access verified (${result.sample_count??0} sample rows).`
      : `${result.status}: ${result.rows_imported||0} rows imported; incremental cursor saved.`;
    if(action==='sync') await Promise.all([refreshItems(),refreshSyncRuns()]);
  } catch(error) {
    $('connectorNotice').textContent=error.message;
    $('connectorNotice').classList.add('error');
  }
}
function restPayload() {
  return {connector_key:$('restKey').value.trim(),endpoint:$('restEndpoint').value.trim(),
    bearer_token:$('restToken').value||null,kind:$('restKind').value,
    cursor_parameter:$('restCursorParameter').value.trim(),record_id_field:$('restRecordIdField').value.trim(),
    field_map:mapFromField('restFieldMap')};
}
function sqlPayload() {
  return {connector_key:$('sqlKey').value.trim(),dsn:$('sqlDsn').value,view:$('sqlView').value.trim(),
    updated_at_column:$('sqlUpdated').value.trim(),primary_key_column:$('sqlPrimary').value.trim(),
    kind:$('sqlKind').value,field_map:mapFromField('sqlFieldMap')};
}
$('testRest').addEventListener('click',()=>{
  if(!$('restForm').reportValidity()) return;
  try { connectorRequest('rest','test',restPayload()); } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
});
$('saveRest').addEventListener('click',()=>{
  if(!$('restForm').reportValidity()) return;
  try { saveConnectorCredentials('rest',restPayload(),'restToken'); } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
});
$('syncSavedRest').addEventListener('click',()=>syncSavedConnector('rest',$('restKey').value.trim()));
$('restForm').addEventListener('submit',(event)=>{
  event.preventDefault();
  try { connectorRequest('rest','sync',restPayload(),'restToken'); } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
});
$('testSql').addEventListener('click',()=>{
  if(!$('sqlForm').reportValidity()) return;
  try { connectorRequest('sql','test',sqlPayload()); } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
});
$('saveSql').addEventListener('click',()=>{
  if(!$('sqlForm').reportValidity()) return;
  try { saveConnectorCredentials('sql',sqlPayload(),'sqlDsn'); } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
});
$('syncSavedSql').addEventListener('click',()=>syncSavedConnector('sql',$('sqlKey').value.trim()));
$('sqlForm').addEventListener('submit',(event)=>{
  event.preventDefault();
  try { connectorRequest('sql','sync',sqlPayload(),'sqlDsn'); } catch(error) { $('connectorNotice').textContent=error.message; $('connectorNotice').classList.add('error'); }
});
