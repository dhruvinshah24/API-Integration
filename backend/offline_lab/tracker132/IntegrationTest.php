<?php
use Illuminate\Support\Facades\{DB,Gate,Http};
use Illuminate\Auth\GenericUser;
use App\Models\GitIssue;
use App\Jobs\{CreateIssue,UpdateIssue};
use OfflineReview\IssueLedger;

final class IntegrationTest extends \Tests\TestCase {
    private function issue(int $local=7): GitIssue {
        return GitIssue::create(['id'=>$local,'title'=>'Original','body'=>'Text','status_id'=>1]);
    }
    private function data(int $number=42,int $second=1): array {
        return ['id'=>901,'number'=>$number,'url'=>$this->repo.'/issues/'.$number,
            'title'=>'Original','body'=>'Text','state'=>'open',
            'updated_at'=>sprintf('2026-01-01T00:00:%02dZ',$second)];
    }
    private function link() {
        return DB::table('issue_links')->where('local',7)->first();
    }
    private function start(): void {
        Http::fakeSequence()->push($this->data(),201);
        (new CreateIssue($this->issue()))->handle();
        self::assertSame(42,$this->link()->number);
    }
    private function hook(string $id, array $data, string $action='edited', bool $valid=true,?string $repo=null) {
        $raw=json_encode(['repository'=>['url'=>$repo??$this->repo],'action'=>$action,'issue'=>$data],JSON_THROW_ON_ERROR);
        return $this->call('POST','/github-webhook',[],[],[],[
            'CONTENT_TYPE'=>'application/json','HTTP_X_GITHUB_DELIVERY'=>$id,'HTTP_X_GITHUB_EVENT'=>'issues',
            'HTTP_X_HUB_SIGNATURE_256'=>'sha256='.hash_hmac('sha256',$raw,$valid?$this->secret:'invalid')
        ],$raw);
    }
    private function blocked(callable $action): void {
        try { $action(); }
        catch (LogicException|RuntimeException $ex) { self::assertNotSame('', $ex->getMessage()); return; }
        self::fail('Expected blocked action');
    }
    public function test_native_route(): void {
        $this->get('/')->assertRedirect('/issues');
        $this->get('/issues')->assertOk()->assertSee('Create an issue');
    }
    public function test_controller_database_queue_and_close_after_restart(): void {
        config(['queue.default'=>'database']);
        Http::fakeSequence()->push($this->data(),201)
            ->push(['title'=>'Edited']+$this->data(42,2),200)
            ->push(['title'=>'Edited','state'=>'closed']+$this->data(42,3),200);
        $this->post('/issues',['title'=>'Original','description'=>'Text'])->assertRedirect('/issues');
        $id=GitIssue::sole()->id;
        foreach (['create','edit','close'] as $step) {
            if ($step==='edit') $this->put('/issues/'.$id,['title'=>'Edited','description'=>'Text'])->assertRedirect('/issues');
            if ($step==='close') $this->delete('/issues/'.$id)->assertRedirect('/issues');
            $this->assertDatabaseCount('jobs',1);
            DB::disconnect();
            $this->connectLedger();
            $job=app('queue')->connection('database')->pop();
            $job->fire();
            $this->assertDatabaseCount('jobs',0);
        }
        self::assertSame('closed',GitIssue::sole()->state);
        $calls=Http::recorded();
        self::assertCount(3,$calls);
        self::assertSame('POST',$calls[0][0]->method());
        foreach ([1,2] as $i) {
            self::assertSame('PATCH',$calls[$i][0]->method());
            self::assertSame($this->repo.'/issues/42',$calls[$i][0]->url());
            self::assertArrayNotHasKey('id',$calls[$i][0]->data());
        }
        self::assertSame(['state'=>'closed'],$calls[2][0]->data());
        self::assertSame(['creating','bound','changing','bound','changing','bound'],
            DB::table('issue_audit')->orderBy('id')->pluck('decision')->all());
    }
    public function test_creation_rejected_once(): void {
        Http::fakeSequence()->push([],422);
        $issue=$this->issue();
        $this->blocked(fn()=>(new CreateIssue($issue))->handle());
        self::assertSame('rejected',$this->link()->state);
        $this->blocked(fn()=>(new CreateIssue($issue))->handle());
        self::assertCount(1,Http::recorded());
    }
    public function test_update_rejection_preserves_identity(): void {
        Http::fakeSequence()->push($this->data(),201)->push([],422);
        (new CreateIssue($this->issue()))->handle();
        $this->blocked(fn()=>(new UpdateIssue(['id'=>7,'title'=>'Edit']))->handle());
        self::assertSame('rejected',$this->link()->state);
        self::assertSame(42,$this->link()->number);
        self::assertSame($this->repo.'/issues/42',Http::recorded()[1][0]->url());
    }
    public function test_signed_delivery_replay_and_stale_events(): void {
        $this->start();
        $data=['title'=>'Latest']+$this->data(42,4);
        $this->hook('d1',$data)->assertOk()->assertJsonPath('result','applied');
        $this->hook('d1',$data)->assertJsonPath('result','duplicate');
        $this->hook('different',$data)->assertJsonPath('result','duplicate');
        $this->hook('d1',$this->data(42,5))->assertStatus(409);
        $this->hook('d2',$this->data(42,3))->assertJsonPath('result','stale');
        $this->hook('d3',$this->data(42,4))->assertJsonPath('result','conflict');
        self::assertSame('Latest',GitIssue::findOrFail(7)->title);
        self::assertSame(1,GitIssue::count());
        $this->assertDatabaseCount('issue_events',3);
    }
    public function test_tombstone_does_not_delete_unrelated_local_record(): void {
        $this->start();
        $this->issue(42);
        $this->hook('closed',['state'=>'closed']+$this->data(42,2),'closed')->assertJsonPath('result','applied');
        self::assertSame('closed',GitIssue::findOrFail(7)->state);
        $this->hook('delete',$this->data(42,3),'deleted')->assertJsonPath('result','applied');
        self::assertNull(GitIssue::find(7));
        self::assertNotNull(GitIssue::find(42));
        $this->hook('late',$this->data(42,4))->assertJsonPath('result','tombstone');
        self::assertNull(GitIssue::find(7));
    }
    public function test_early_event_reprocessed_only_after_verified_binding(): void {
        $data=['title'=>'Remote edit']+$this->data(42,3);
        $this->hook('early',$data)->assertJsonPath('result','unbound');
        self::assertSame(0,GitIssue::count());
        $this->start();
        $this->hook('early',$data)->assertJsonPath('result','applied');
        $this->hook('early',$data)->assertJsonPath('result','duplicate');
        $this->assertDatabaseCount('issue_events',1);
        self::assertSame('Remote edit',GitIssue::sole()->title);
    }
    public function test_wrong_signature_repo_identity_or_shape(): void {
        $this->start();
        $this->hook('fake',$this->data(),'edited',false)->assertForbidden();
        $this->hook('wrong',$this->data(),'edited',true,'other')->assertStatus(422);
        $this->hook('bad',['number'=>'42']+$this->data())->assertStatus(422);
        $this->hook('id',['id'=>2]+$this->data(42,2))->assertJsonPath('result','conflict');
        $this->assertDatabaseCount('issue_events',1);
        self::assertSame('Original',GitIssue::sole()->title);
    }
    public function test_pending_local_edit_is_never_overwritten(): void {
        $this->start();
        GitIssue::sole()->update(['title'=>'Local']);
        $this->hook('edit',$this->data(42,3))->assertJsonPath('result','conflict');
        self::assertSame('Local',GitIssue::sole()->title);
    }
    public function test_lost_acknowledgement_requires_authorized_evidence(): void {
        Http::fakeSequence()->push([],503);
        $issue=$this->issue();
        $this->blocked(fn()=>(new CreateIssue($issue))->handle());
        self::assertSame('uncertain',$this->link()->state);
        $this->connectLedger();
        $this->blocked(fn()=>(new CreateIssue($issue))->handle());
        $claim=$this->link()->claim;
        $this->hook('evidence',$this->data(),'opened')->assertJsonPath('result','unbound');
        $proof=DB::table('issue_events')->sole()->digest;
        $reconcile=fn()=>app(IssueLedger::class)->reconcile(7,$claim,$this->data(),$proof);
        Gate::define('reconcile-issue',fn($user,$repo,$id)=>$user->id===12 && $repo===$this->repo && $id===7);
        try { $reconcile(); self::fail('unauthorized recovery'); }
        catch (\Illuminate\Auth\Access\AuthorizationException) { self::assertSame('uncertain',$this->link()->state); }
        $this->actingAs(new GenericUser(['id'=>12]));
        $this->blocked(fn()=>app(IssueLedger::class)->reconcile(7,$claim,$this->data(),''));
        $this->blocked(fn()=>app(IssueLedger::class)->reconcile(7,$claim,$this->data(),hash('sha256','unverified')));
        $this->blocked(fn()=>app(IssueLedger::class)->reconcile(7,$claim,$this->data(82),$proof));
        $reconcile();
        self::assertSame('reconciled',DB::table('issue_events')->sole()->decision);
        $this->blocked($reconcile);
        self::assertSame('bound',$this->link()->state);
        self::assertSame('12',DB::table('issue_audit')->where('decision','reconciled')->sole()->actor);
        self::assertCount(1,Http::recorded());
    }
    public function test_interrupted_worker_cannot_be_reclaimed_or_overwritten(): void {
        $this->issue();
        $worker=app(IssueLedger::class);
        $worker->claim($this->repo,7,true);
        DB::disconnect();
        $this->connectLedger();
        $this->blocked(fn()=>app(IssueLedger::class)->claim($this->repo,7,true));
        $this->hook('early',$this->data())->assertJsonPath('result','unbound');
        self::assertSame('creating',$this->link()->state);
        $this->assertDatabaseCount('issue_audit',1);
    }

    public function test_wrong_response_content_quarantined(): void {
        Http::fakeSequence()->push(['title'=>'Another issue']+$this->data(),201);
        $this->blocked(fn()=>(new CreateIssue($this->issue()))->handle());
        self::assertNull($this->link()->number);
        self::assertSame('uncertain',$this->link()->state);
    }
    public function test_collision_does_not_replace_original_binding(): void {
        Http::fakeSequence()->push($this->data(),201)->push($this->data(),201);
        (new CreateIssue($this->issue()))->handle();
        try { (new CreateIssue($this->issue(8)))->handle(); self::fail('collision'); }
        catch (\Illuminate\Database\UniqueConstraintViolationException) {
            self::assertSame('bound',$this->link()->state);
            self::assertSame('creating',DB::table('issue_links')->where('local',8)->sole()->state);
        }
    }
    public function test_separate_connection_cannot_steal_claim(): void {
        $this->issue();
        app(IssueLedger::class)->claim($this->repo,7,true);
        config(['database.connections.other'=>config('database.connections.sqlite')]);
        $second=DB::connection('other');
        self::assertNotSame(DB::connection()->getPdo(),$second->getPdo());
        $this->blocked(fn()=>(new IssueLedger($second,$this->repo,$this->secret))->claim($this->repo,7,true));
        self::assertSame(1,$second->table('issue_audit')->count());
    }
}
