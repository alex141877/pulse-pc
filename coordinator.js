'use strict';
let coordinatorHost = localStorage.getItem('pulsepc.coordinator') || '';
let coordinatorCluster = localStorage.getItem('pulsepc.coordinatorCluster') || '';
let coordinatorData;
let coordinatorAssignments = [];
let coordinatorError = '';
let coordinatorRequest;
let coordinatorTime = 0;
function coordinatorPc() {
  return pcs.find(pc => pc.inTopology && pc.url === coordinatorHost);
}
function coordinatorAssigned(pc,program) {
  return coordinatorAssignments.includes(pc.url + '/' + program.id);
}
async function refreshCoordinator(force=false) {
  if (coordinatorRequest || (!force && Date.now()-coordinatorTime < 10000)) return;
  const candidates = pcs.filter(pc=>pc.inTopology);
  const preferred = coordinatorPc();
  coordinatorRequest = true;
  try {
    const choices = (await Promise.all(candidates.map(async pc=>{
      try { return {pc,data:await api(pc,'/api/coordinator')}; } catch { return null; }
    }))).filter(Boolean);
    let selected;
    if (coordinatorCluster) {
      const cluster = choices.filter(item=>item.data.cluster===coordinatorCluster);
      selected = cluster.find(item=>item.pc===preferred && item.pc.control) ||
        cluster.find(item=>item.pc.control) || cluster.find(item=>item.pc===preferred) || cluster[0];
    } else {
      const configured = choices.filter(item=>item.data.cluster || item.data.rules.length);
      const groups = new Set(configured.map(item=>item.data.cluster || item.pc.url));
      if (groups.size > 1) throw Error('Plusieurs bases distinctes ont été détectées. Regroupe les règles sur le même cluster.');
      const eligible = configured.length ? configured : choices.filter(item=>item.data.storage);
      selected = eligible.find(item=>item.pc===preferred && item.pc.control) ||
        eligible.find(item=>item.pc.control) || eligible.find(item=>item.pc===preferred) || eligible[0] ||
        choices.find(item=>item.pc===preferred) || choices.find(item=>item.pc.control) || choices[0];
      if (preferred && !choices.some(item=>item.pc===preferred) && !selected?.data.cluster) selected = undefined;
    }
    if (!selected) throw Error(candidates.length ? 'La DB est indisponible. Vérifie les agents et Tailscale.' : 'Ajoute un PC dans Nœuds pour accéder à la DB.');
    const {pc,data} = selected;
    coordinatorHost = pc.url;
    coordinatorCluster = data.cluster || '';
    localStorage.setItem('pulsepc.coordinator',coordinatorHost);
    localStorage.setItem('pulsepc.coordinatorCluster',coordinatorCluster);
    coordinatorData = data;
    coordinatorError = '';
    coordinatorAssignments = data.rules.flatMap(r=>r.config.peers.filter(p=>p.url === r.owner).map(p=>p.url+'/'+p.program));
  } catch(e) {
    coordinatorError = e.message;
    coordinatorData = null; coordinatorAssignments = [];
  } finally {
    coordinatorRequest = false;
    coordinatorTime = Date.now();
    if (panelPc === 'db') drawCoordinator();
  }
}
function openCoordinator(event) {
  panelPc = 'db'; panelReturn = event.currentTarget;
  drawCoordinator(); refreshCoordinator(true); q('#topology-close').focus();
}
function drawCoordinator() {
  const pc = coordinatorPc();
  const panel = q('#topology-panel');
  const scrollTop = panel.scrollTop;
  panel.hidden = false;
  q('#topology-panel-title').textContent = 'DB';
  q('#topology-panel-pc').textContent = 'Applications partagées';
  const list = q('#topology-panel-apps');
  const storage=el('section',undefined,'db-storage');
  const usage = coordinatorData?.storage;
  const gb = n=>(n/1e9).toLocaleString('fr-FR',{maximumFractionDigits:2})+' Go';
  const bar = el('progress');
  bar.max = usage?.capacity || 1e10;
  bar.setAttribute('aria-label','Stockage Backblaze');
  if (usage) bar.value = usage.used;
  else bar.hidden = true;
  storage.append(el('strong','Stockage · ' + gb(bar.max)),bar);
  storage.append(el('small',usage ? gb(usage.used)+' utilisés · '+gb(Math.max(0,usage.capacity-usage.used))+' restants' :
    'Utilisation indisponible.','muted'));
  list.replaceChildren(storage);
  if (coordinatorError) list.append(el('p',coordinatorError));
  if (pc && coordinatorData) {
    for (const r of coordinatorData.rules) {
      const box=el('article',undefined,'panel'), cfg=r.config;
      const host=cfg.peers.find(p=>p.url===r.owner);
      const labels={cpu:'CPU ≥ '+cfg.threshold+' %',critical:'État critique',offline:'Perte de signal'};
      const conditions=(cfg.conditions || [cfg.trigger]).map(id=>labels[id]).filter(Boolean);
      box.append(el('strong',cfg.name),el('p',host?.name || 'En attente d’un hôte'));
      if (conditions.length) box.append(el('small',conditions.join(' ou ')+' · '+cfg.minutes+' min','muted'));
      box.append(el('p',r.message));
      if (cfg.alwaysOn) box.append(el('small','Maintien en marche activé','muted'));
      if (cfg.backupInterval) {
        box.append(el('p',r.checkpoint?.message || 'Première sauvegarde en attente.','muted'));
        if (r.checkpoint?.completed) box.append(el('small','Dernière publication · ' +
          new Date(r.checkpoint.completed * 1000).toLocaleString('fr-FR')));
      }
      box.append(button('Retirer la règle',async()=>{
        if (!confirm('Arrêter la surveillance de cette application ?')) return;
        try {await api(pc,'/api/coordinator',{remove:r.id});await refreshCoordinator(true);} catch(e){window.alert(e.message);}
      }));
      list.append(box);
    }
    if (!coordinatorData.rules.length) list.append(el('p','Aucune application relayée.'));
  }
  const add=q('#topology-panel-add');
  add.hidden=false;add.disabled=!pc?.control || !coordinatorData;
  add.textContent='Ajouter une application';add.onclick=()=>coordinatorEditor(pc);
  panel.scrollTop = scrollTop;
}
function coordinatorEditor(coordinator) {
  const body=dialogBody('Relayer une application');
  const {form,error}=setupForm(body);
  const name=el('input');name.required=true;name.maxLength=80;field(form,'Nom de l’application',name);
  function menu(label,options) {
    const select=el('select');
    for(const [value,text] of options) select.append(new Option(text,value));
    field(form,label,select);return select;
  }
  function number(parent,label,value,max) {
    const input=el('input');
    Object.assign(input,{type:'number',min:1,max,value,required:true});
    field(parent,label,input);return input;
  }
  const supportsConditions=(state.get(coordinator.id)?.data?.apiVersion || 0) >= 11;
  const conditions=el('fieldset',undefined,'db-conditions');
  conditions.append(el('legend','Conditions de relais'));
  const triggers = {};
  for (const [id,label] of [['offline','PC hors ligne'],['cpu','CPU élevé'],['critical','État critique']]) {
    const input=el('input');
    input.type=supportsConditions ? 'checkbox' : 'radio';
    input.name='relay-condition';
    input.checked=id==='offline';
    field(conditions,label,input);
    triggers[id]=input;
  }
  const threshold=number(conditions,'Seuil CPU (%)',100,100);
  const minutes=number(conditions,'Durée avant relais (minutes)',5,1440);
  function updateConditions() {
    threshold.parentElement.hidden=!triggers.cpu.checked;
    minutes.parentElement.hidden=!Object.values(triggers).some(input=>input.checked) && !alwaysOn.checked;
  }
  for (const input of Object.values(triggers)) input.onchange=updateConditions;
  form.append(conditions);
  const mode=menu('Choix du PC de secours',[['priority','Dans l’ordre indiqué'],['free','CPU et RAM les plus libres']]);
  form.append(el('p','Sélectionne le programme sur chaque PC. Priorité 1 pour la source, puis 2, 3… pour les PC de secours.'));
  const backup=el('input');
  backup.placeholder='Ex. monde-minecraft';backup.pattern='[a-z0-9_-]{1,80}';
  field(form,'Identifiant de sauvegarde B2 (facultatif)',backup);
  const maxAge=number(form,'Âge maximal de la sauvegarde (minutes)',1440,10080);
  const alwaysOn=el('input');
  alwaysOn.type='checkbox';
  alwaysOn.checked=true;
  alwaysOn.onchange=updateConditions;
  field(form,'Maintenir cette application en marche',alwaysOn);
  const interval=number(form,'Sauvegarde automatique toutes les X minutes (0 = désactivée)',0,10080);
  interval.min=0;
  alwaysOn.disabled = interval.disabled = (state.get(coordinator.id)?.data?.apiVersion || 0) < 9;
  if (alwaysOn.disabled) alwaysOn.checked=false;
  updateConditions();
  if (interval.disabled) form.append(el('p','Mets à jour l’agent du coordinateur pour les sauvegardes périodiques et le maintien en marche.','muted'));
  const rows=[];
  const participants=el('details',undefined,'db-participants');
  participants.append(el('summary','Applications installées sur les PC'));
  for(const pc of pcs.filter(p=>p.inTopology && p.control)){
    const section=el('div',undefined,'panel'),program=el('select');
    program.append(new Option('Ignorer ce PC',''));
    for(const item of topologyPrograms(pc)) program.append(new Option(item.name,item.id));
    field(section,pc.name,program);
    const order=number(section,'Priorité',Math.min(rows.length+1,16),16);
    rows.push({pc,program,order});participants.append(section);
  }
  participants.open=true;
  form.append(participants);
  form.append(el('p','Le coordinateur recevra les jetons des PC sélectionnés. Pour une application avec fichiers, configure ses sauvegardes et sa restauration avant d’activer le relais.'));
  const submit=el('button','Activer la règle');submit.type='submit';
  const verify=el('button','Vérifier les PC');
  verify.type='submit';
  verify.hidden=(state.get(coordinator.id)?.data?.apiVersion || 0) < 10;
  form.append(error,verify,submit,dialogCloseButton());
  form.onsubmit=async event=>{
    event.preventDefault();
    const check = event.submitter === verify;
    const selected=rows.filter(r=>r.program.value).sort((a,b)=>a.order.valueAsNumber-b.order.valueAsNumber);
    if(selected.length<2 || selected[0].order.valueAsNumber!==1 || new Set(selected.map(r=>r.order.valueAsNumber)).size!==selected.length){
      error.textContent='Choisis au moins deux PC et des priorités distinctes commençant à 1.';return;
    }
    const peers=selected.map(({pc,program})=>({name:pc.name,url:pc.url,token:pc.token,control:pc.control,program:program.value}));
    verify.disabled=submit.disabled=true;
    error.textContent=check ? "Vérification en cours…" : "";
    try{
      const enabled=Object.keys(triggers).filter(id=>triggers[id].checked);
      await api(coordinator,'/api/coordinator',{check,name:name.value,trigger:enabled[0] || 'offline',
        ...(supportsConditions ? {conditions:enabled} : {}),minutes:minutes.valueAsNumber,
        threshold:threshold.valueAsNumber,mode:mode.value,alwaysOn:alwaysOn.checked,backup:backup.value.trim(),maxAge:maxAge.valueAsNumber,backupInterval:interval.valueAsNumber,peers});
      if (check) error.textContent='Configuration trouvée sur tous les PC sélectionnés.';
      else {q('#program-dialog').close();await refreshCoordinator(true);}
    }catch(e){error.textContent=e.message;}finally{verify.disabled=submit.disabled=false;}
  };
}

async function canLeaveTopology(pc) {
  const host=coordinatorPc();
  if (!host) return true;
  try {
    const {rules}=await api(host,'/api/coordinator');
    if (rules.some(r=>host.url===pc.url || r.config.peers.some(peer=>peer.url===pc.url))) {
      window.alert('Retire les règles qui utilisent ce PC dans Nœuds → DB.');return false;
    }
    return true;
  } catch {
    return window.confirm('Le coordinateur est inaccessible. As-tu vérifié que ce PC ne participe à aucune règle active ?');
  }
}
