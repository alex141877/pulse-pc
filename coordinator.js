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
  const pc = coordinatorPc();
  if (!pc || coordinatorRequest === pc || (!force && Date.now()-coordinatorTime < 10000)) return;
  coordinatorRequest = pc;
  try {
    let selected = pc;
    let data;
    try {
      data = await api(pc,'/api/coordinator');
      if (coordinatorCluster && data.cluster !== coordinatorCluster) throw Error('Ce PC a quitté le cluster.');
    } catch (initialError) {
      if (!coordinatorCluster) throw initialError;
      const alternatives = pcs.filter(other=>other !== pc && other.inTopology);
      const fallback = await Promise.any(alternatives.map(async other=>{
        const candidate = await api(other,'/api/coordinator');
        if (candidate.cluster !== coordinatorCluster) throw Error('Cluster différent.');
        return {selected:other,data:candidate};
      })).catch(()=>null);
      if (!fallback) throw initialError;
      ({selected,data} = fallback);
    }
    if (coordinatorPc() !== pc) return;
    coordinatorHost = selected.url;
    coordinatorCluster = data.cluster || '';
    localStorage.setItem('pulsepc.coordinator',coordinatorHost);
    localStorage.setItem('pulsepc.coordinatorCluster',coordinatorCluster);
    coordinatorData = data;
    coordinatorError = '';
    coordinatorAssignments = data.rules.flatMap(r=>r.config.peers.filter(p=>p.url === r.owner).map(p=>p.url+'/'+p.program));
  } catch(e) {
    if (coordinatorPc() !== pc) return;
    coordinatorError = 'Coordinateur indisponible. Vérifie Tailscale et la version de l’agent Debian. '+e.message;
    coordinatorData = null; coordinatorAssignments = [];
  } finally {
    if (coordinatorRequest === pc) {
      coordinatorRequest = null; coordinatorTime = Date.now();
      if (panelPc === 'db') drawCoordinator();
    }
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
  q('#topology-panel-pc').textContent = coordinatorCluster ? 'Cluster · accès par ' + (pc?.name || 'un nœud') : (pc?.name || 'Choisir le coordinateur');
  const list = q('#topology-panel-apps');
  const picker = el('select');
  picker.setAttribute('aria-label','PC coordinateur');
  picker.append(new Option('Choisir un PC',''));
  for (const p of pcs.filter(p=>p.inTopology)) picker.append(new Option(p.name,p.url));
  picker.value = pc?.url || '';
  picker.disabled = !!coordinatorData?.rules.length;
  picker.onchange = ()=>{
    if (pc && !coordinatorData && !confirm('Les règles de l’ancien coordinateur peuvent encore tourner. As-tu vérifié leur arrêt ?')) {picker.value=pc.url;return;}
    coordinatorHost = picker.value;
    coordinatorCluster = '';
    localStorage.removeItem('pulsepc.coordinatorCluster');
    localStorage.setItem('pulsepc.coordinator',coordinatorHost);
    coordinatorData = null; coordinatorAssignments=[]; coordinatorError='';
    drawCoordinator(); refreshCoordinator(true);
  };
  list.replaceChildren(picker);
  if (coordinatorError) list.append(el('p',coordinatorError));
  if (pc && coordinatorData) {
    const usage = coordinatorData.storage;
    if (usage) {
      const bar = el('progress');bar.max=usage.capacity;bar.value=usage.used;
      const gb = n=>(n/1e9).toLocaleString('fr-FR',{maximumFractionDigits:2})+' Go';
      list.append(el('p',gb(usage.used)+' utilisés · '+gb(Math.max(0,usage.capacity-usage.used))+' restants'),bar);
    } else list.append(el('p','Stockage B2 non configuré ou indisponible.','muted'));
    for (const r of coordinatorData.rules) {
      const box=el('article',undefined,'panel'), cfg=r.config;
      const host=cfg.peers.find(p=>p.url===r.owner);
      const condition={cpu:'CPU ≥ '+cfg.threshold+' %',critical:'État critique',offline:'Perte de signal'}[cfg.trigger];
      box.append(el('strong',cfg.name),el('p',condition+' pendant '+cfg.minutes+' min · '+host.name),el('p',r.message));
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
  const trigger=menu('Déclencher le relais',[['cpu','CPU élevé'],['critical','État critique'],['offline','PC hors ligne']]);
  const threshold=number(form,'Seuil CPU (%)',100,100);
  trigger.onchange=()=>threshold.parentElement.hidden=trigger.value!=='cpu';
  const minutes=number(form,'Durée continue (minutes)',5,1440);
  const mode=menu('Choix du PC de secours',[['priority','Dans l’ordre indiqué'],['free','CPU et RAM les plus libres']]);
  form.append(el('p','Sélectionne le programme sur chaque PC. Priorité 1 pour la source, puis 2, 3… pour les PC de secours.'));
  const backup=el('input');
  backup.placeholder='Ex. monde-minecraft';backup.pattern='[a-z0-9_-]{1,80}';
  field(form,'Identifiant de sauvegarde B2 (facultatif)',backup);
  const maxAge=number(form,'Âge maximal de la sauvegarde (minutes)',1440,10080);
  const alwaysOn=el('input');
  alwaysOn.type='checkbox';
  field(form,'Maintenir cette application en marche',alwaysOn);
  const interval=number(form,'Sauvegarde automatique toutes les X minutes (0 = désactivée)',0,10080);
  interval.min=0;
  alwaysOn.disabled = interval.disabled = (state.get(coordinator.id)?.data?.apiVersion || 0) < 9;
  if (interval.disabled) form.append(el('p','Mets à jour l’agent du coordinateur pour les sauvegardes périodiques et le maintien en marche.','muted'));
  const rows=[];
  for(const pc of pcs.filter(p=>p.inTopology && p.control)){
    const section=el('div',undefined,'panel'),program=el('select');
    program.append(new Option('Ignorer ce PC',''));
    for(const item of topologyPrograms(pc)) program.append(new Option(item.name,item.id));
    field(section,pc.name,program);
    const order=number(section,'Priorité',Math.min(rows.length+1,16),16);
    rows.push({pc,program,order});form.append(section);
  }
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
      await api(coordinator,'/api/coordinator',{check,name:name.value,trigger:trigger.value,minutes:minutes.valueAsNumber,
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
