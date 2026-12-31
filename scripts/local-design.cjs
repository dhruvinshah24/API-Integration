// Windows-only, started by local-design.ps1. Never save browser auth state.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const { chromium } = require(path.resolve('node_modules/playwright'));
const base = 'http://127.0.0.1:5202';
const state = path.join(process.env.LOCALAPPDATA, 'IAP-Fiscus-r2');
const marker = path.join(state, 'case.txt');
const artifacts = path.resolve('../artifacts/fiscus-warehouse-implementation-plan');
const creating = process.argv[2] === 'Create';
const visible = process.argv[2] === 'Browser';
const title = 'Fiscus · Warehouse Laravel — Statement intake';
const doc = path.join(artifacts,'20261223-1798007382814','Fiscus-Warehouse-Integration-SANITIZED.postman_collection.json');
const repo = path.join(process.env.USERPROFILE,'Downloads','Fiscus-Warehouse-Plan-Test','Warehouse-Laravel-Source-Slice-For-Analysis (1).zip');
const login = process.env.DEMO_LOGIN;
delete process.env.DEMO_LOGIN;
async function main(){
  if (creating) {
    assert(!fs.existsSync(marker),'Case already created');
    for (const [p,digest] of [[doc,'acc5cb388fba3fcdfbe9d54358dd8f6d1ccc1e2159eb3828329dc7e088b6d656'],
      [repo,'1f61cbadadf4ea2e48ae62288b1a1f676dc779f5f0c652cead08a28647656086']]){
      assert.equal(crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex'),digest);
    }
  }
  const browser=await chromium.launch({channel:'msedge',headless:!visible});
  const page=await browser.newPage({viewport:{width:1480,height:1000},serviceWorkers:'block'});
  const errors=[],outside=[],requests=[];
  let latest,auth;
  page.setDefaultTimeout(40000);
  await page.route('**/*',route=>{
    if(new URL(route.request().url()).origin===base)return route.continue();
    outside.push('blocked');
    return route.abort();
  });
  page.on('console',m=>{if(m.type()==='error')errors.push('console error')});
  page.on('pageerror',()=>errors.push('page error'));
  page.on('response',async r=>{
    const url=new URL(r.url());
    if(!url.pathname.startsWith('/api/'))return;
    const key=[r.status(),r.request().method(),url.pathname];
    requests.push(key);
    if(r.status()>=400)console.log(...key);
    if(r.status()===200 && url.pathname.endsWith('/jobs')){
      const h=await r.request().allHeaders();
      auth={Authorization:h.authorization,'X-Workspace-Id':h['x-workspace-id']};
    }
  });
  const role=(kind,name)=>page.getByRole(kind,{name,exact:typeof name==='string'});
  const button=name=>role('button',name).click();
  const tab=name=>role('tab',name).click();
  const signIn=async()=>{
    await page.getByLabel(/email/i).fill('dev@local.dev');
    await page.getByLabel(/password/i).fill(login);
    await button(/sign in/i);
    await role('button',/sign out/i).waitFor();
  };
  const ready=async (suffix,click)=>{
    const res=page.waitForResponse(r=>new URL(r.url()).pathname.endsWith(suffix)&&r.status()===200,{timeout:100000});
    await click();
    await res;
    console.log('Ready',suffix);
  };
  try{
    await page.goto(base+'/login');
    await signIn();
    if(creating){
      await role('link',/new integration/i).click();
      await page.getByLabel(/integration title/i).fill(title);
      await page.getByLabel(/goal & integration scope/i).fill('Allow an authorized Warehouse supplier to submit a bank statement PDF as a Base64 data URI to POST /case and receive a case reference. POST /auth/login is only a prerequisite. Do not alter Depot, add callbacks, status polling or report download. Partial source slice.');
      await button(/create integration case/i);
      await tab(/documentation/i);
      const id=new URL(page.url()).pathname.split('/').pop();
      assert.match(id,/^[a-f0-9-]{36}$/);
      fs.writeFileSync(marker,id,{flag:'wx'});
      console.log('Created',id);
      await page.getByLabel('Select documentation files').setInputFiles(doc);
      await button(/upload selected documentation/i);
      await ready('/service-spec',()=>button(/run documentation analysis/i));
      await tab(/php repo/i);
      await page.getByLabel('Select PHP repository ZIP archive').setInputFiles(repo);
      await button('Upload PHP ZIP');
      await ready('/capability-map',()=>button(/run php ast analysis/i));
      await tab('Gap Analysis');
      await ready('/gaps',()=>button('Run Gap Analysis'));
      await tab('Plan Review');
      await button('Generate Integration Plan');
      await page.getByText(/Implementation design available/).waitFor({timeout:80000});
      console.log('Design ready');
      return;
    }
    const id=fs.readFileSync(marker,'utf8').trim();
    const dashboard=page.locator('a[href="/integrations/'+id+'"]').first();
    await dashboard.waitFor();
    if(!visible)assert((await dashboard.innerText()).includes('design and reports ready'));
    await dashboard.click();
    assert(new URL(page.url()).pathname.endsWith(id));
    if(visible){await page.waitForEvent('close',{timeout:0});return;}
    const out=path.join(artifacts,"local-workspace-r2","browser-"+Date.now());
    fs.mkdirSync(out,{recursive:true});
    console.log("Evidence",path.basename(out));
    const shot=async(name)=>{console.log(name);await page.waitForTimeout(350);await page.screenshot({path:path.join(out,name+".png")});};
    const find=async text=>page.getByText(text).first().waitFor({timeout:12000});
    const prefix=base+"/api/v1/integrations/"+id+"/";
    const inspect=async()=>{
      await find("View design and reports");
      await find(/17 PHP files discovered/);
      const overview=await page.locator('.design-sources').innerText();
      for(const text of [path.basename(doc),path.basename(repo),"laravel","POST /auth/login","POST /case","17 analysed","0 skipped"]){
        assert(overview.includes(text),"Missing "+text);
      }
      await shot("02-overview");
      await tab(/documentation/i);
      await find(path.basename(doc));await find(/ServiceSpec/);await shot('03-spec');
      await tab(/php repo/i);
      await find(path.basename(repo));await find(/CapabilityMap/);await shot('04-repository');
      await tab("Gap Analysis");
      await find("Download Gap Analysis Report");await find(/All new work requires investigation/);await shot('05-gaps');
      await tab("Plan Review");
      await find("Generated reports");
      const view=page.locator(".design-view");
      assert.equal(await view.locator("[data-requirement]").count(),16);
      assert.equal(await view.locator("details").count(),25);
      await find("18 proposed checks");
      await view.evaluate(el=>el.scrollIntoView({block:"start"}));
      await shot('06-design');
      await button('Load synthetic PDF');
      await button('Run mock submission');
      await find(/DEMO-CASE-001/);
      await page.locator('.design-demo').evaluate(el=>el.scrollIntoView({block:"center"}));
      await shot('07-simulation');
      await button('Run mock submission');await find(/Duplicate blocked/);
      const search=view.getByRole('searchbox');
      await search.fill('POST /auth/login');assert.equal(await view.locator('[data-requirement]').count(),7);
      await search.fill('');
      await view.locator('[data-requirement] summary').first().click();
      await shot('08-trace');
      assert.equal(await role('button',/Submit for Review|Approve Plan|Apply patch/).count(),0);
      for(const b of await view.locator(".design-downloads button").all()){
        const [dl]=await Promise.all([page.waitForEvent("download"),b.click()]);
        const file=path.join(out,path.basename(dl.suggestedFilename()));
        await dl.saveAs(file);assert(fs.statSync(file).size>100);
      }
      assert.equal(fs.readdirSync(out).filter(n=>!n.endsWith('.png')).length,8);
      await tab('Jobs');await find(/generate_plan|generate plan|plan generation/i);await shot("09-history");
    };
    await inspect();
    await tab("Plan Review");await find("Generated reports");
    await page.waitForLoadState('networkidle');
    await page.reload();
    await signIn();
    await find("Generated reports");
    assert.equal(new URL(page.url()).searchParams.get("tab"),"plans");
    await page.getByRole("link",{name:"Integrations",exact:true}).first().click();
    await find("Design-only plan and reports");await shot("01-list");
    await role("link",title).first().click();await find("View design and reports");
    await tab("Plan Review");await find("Generated reports");
    await page.waitForLoadState('networkidle');
    const savedJobs=await page.request.get(base+"/api/v1/jobs?case_id="+id,{headers:auth});
    assert.equal(savedJobs.status(),200);
    latest=(await savedJobs.json()).items;
    const job=latest.find(x=>x.case_id===id&&x.job_type==="generate_plan"&&x.status==="succeeded");
    assert(job && job.result_json.status==="design_only");
    const design="plan-designs/"+job.id;
    const get=async(url,status=200,headers=auth)=>{
      const resp=await page.request.get(url,{headers});assert.equal(resp.status(),status,"GET "+url);return resp;
    };
    const models={};
    for(const suffix of ['documentation','repository','service-spec','capability-map','gaps?limit=100','plans',design]){
      models[suffix]=await (await get(prefix+suffix)).json();
    }
    const d=models[design];assert.equal(d.digest,job.result_json.design_sha256);
    assert.equal(models.plans.total,0);
    assert(d.trace.every(x=>x.disposition==='investigation'&&x.classification==='missing'));
    assert.equal(new Set(d.trace.map(x=>x.id)).size,16);
    const reports=d.reports;
    const testMarker=path.join(state,"access-control.txt");
    if(!fs.existsSync(testMarker)){
      const other=await page.request.post(base+"/api/v1/integrations",{headers:auth,data:{title:"Read boundary check",goal:"Verify isolation of this local demo."}});
      assert.equal(other.status(),201);fs.writeFileSync(testMarker,(await other.json()).id,{flag:'wx'});
    }
    const other=prefix.replace(id,fs.readFileSync(testMarker,"utf8"));
    for(const suffix of [design,...reports.map(x=>design+'/'+x),'service-spec','capability-map','gaps'])await get(other+suffix,404);
    for(const suffix of [design,...reports.map(x=>design+'/'+x)])await get(prefix+suffix,401,{});
    for(const [k,v] of Object.entries({documentation:"sources",repository:"repositories"}))assert.equal((await (await get(other+k)).json())[v].length,0);
    await get(prefix+design+"/unknown.zip",404);
    const evidence={id,job:job.id,digest:d.digest,rules:d.rules,checks:d.sections.flatMap(x=>x.checks).length,
      snapshot:d.snapshot,docBundle:d.bundle,components:d.proposals.length,rows:d.trace.length,downloads:reports.length,
      requests,errors,outside,refreshWithSignIn:true,otherCase:"blocked",anonymous:"blocked"};
    fs.writeFileSync(path.join(out,"verification.json"),JSON.stringify(evidence,null,2));
    console.log({...evidence,requests:requests.length});
    assert.equal(errors.length,0);assert.equal(outside.length,0);
    assert(requests.every(x=>x[0]<400));
  } catch(e){
    await page.screenshot({path:path.join(state,"debug-"+Date.now()+".png")}).catch(()=>{});
    console.error(e.name,String(e.message).split('\n').slice(0,4).join(" ").slice(0,230),e.stack?.split('local-design.cjs:').pop().slice(0,10));
    console.error('Latest jobs',latest?.map(j=>[j.job_type,j.status,j.id]));
    console.error('Actions',await page.getByRole('button').allTextContents().catch(()=>[]));
    process.exitCode=1;
  } finally {await browser.close();}
}
main().catch(e=>{console.error(e.name,e.code||'setup failed');process.exitCode=1;});
