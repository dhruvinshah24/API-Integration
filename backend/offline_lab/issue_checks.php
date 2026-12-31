<?php
namespace {
    use App\Jobs\CreateIssue;
    use App\Jobs\UpdateIssue;
    use OfflineReview\IssueLedger;
    use Illuminate\Support\Facades\Http;

    $repo = 'https://local.invalid/repos/group/test';
    $_SERVER['GITHUB_REPO'] = $repo;
    $_SERVER['GITHUB_TOKEN'] = 'offline-placeholder';
    $file = 'sqlite:/tmp/review.sqlite';
    function setupBindings(string $dsn): PDO {
    $sql = new PDO($dsn);
    $sql->exec("CREATE TABLE bindings (
        repo TEXT NOT NULL, local_id INTEGER NOT NULL CHECK(local_id>0),
        remote_number INTEGER CHECK(remote_number>0),
        state TEXT NOT NULL CHECK(state IN ('creating','changing','rejected','uncertain','bound')),
        CHECK(state NOT IN ('bound','changing') OR remote_number IS NOT NULL),
        PRIMARY KEY(repo,local_id), UNIQUE(repo,remote_number))");
    return $sql;
    }
    $sql = setupBindings('sqlite::memory:');
    app()->instance(IssueLedger::class, new IssueLedger($sql, $repo));

    function stateOf(int $local): array {
        global $sql, $repo;
        $q=$sql->prepare('SELECT remote_number,state FROM bindings WHERE repo=? AND local_id=?');
        $q->execute([$repo,$local]);
        return $q->fetch(PDO::FETCH_NUM) ?: [];
    }
    function exercise(string $job, mixed $data, int $code, mixed $payload): array {
        $http=setupHttp();
        $http->fake(['*'=>$code===0 ? Http::failedConnection() : Http::response($payload, $code)]);
        $error=simulate($job,fn()=>(new $job($data))->handle());
        $requests=$http->recorded();
        $request=$requests->first()[0]??null;
        return ['local'=>$data['id'],'exception'=>$error,'count'=>$requests->count(),'sent'=>$request?->url(),
            'method'=>$request?->method(),'body'=>$request?->data(),
            'auth'=>$request?->hasHeader('Authorization'),'binding'=>stateOf($data['id'])];
    }
    $data=['id'=>7,'title'=>'Fixture'];
    // Independent cases. A create must start unbound. The update starts with 7 mapped to 42.
    $one=exercise(CreateIssue::class,$data,422,['error'=>'invalid']);
    recordCase('reject POST 422',$one['exception']===RuntimeException::class &&
        $one['count']===1 && $one['method']==='POST' && $one['binding']===[null,'rejected'], $one);
    $replay=exercise(CreateIssue::class,$data,201,[]);
    recordCase('rejected create replay',$replay['count']===0 &&
        $replay['exception']===LogicException::class,$replay);
    $sql=setupBindings($file);
    app()->instance(IssueLedger::class,new IssueLedger($sql,$repo));
    $repoSeed=$sql->prepare("INSERT INTO bindings VALUES(?,?,?,'bound')");
    $repoSeed->execute([$repo,7,42]);
    $two=exercise(UpdateIssue::class,['id'=>7,'title'=>'Fixture'],422,['error'=>'invalid']);
    recordCase('reject PATCH 422',$two['exception']===RuntimeException::class &&
        $two['count']===1 && $two['method']==='PATCH' && $two['binding']===[42,'rejected'], $two);
    recordCase('remote number',$two['sent']===$repo.'/issues/42' &&
        $two['body']===['title'=>'Fixture'] && $two['auth'], $two);
    $issue=fn($number)=>['number'=>$number,'id'=>991,'url'=>$repo.'/issues/'.$number];
    $model=new \App\Models\GitIssue();
    $model->setRawAttributes(['id'=>9,'title'=>'Clean','status_id'=>5,'body'=>'Details']);
    $created=exercise(CreateIssue::class,$model,201,$issue(77));
    recordCase('creation stores number not id',$created['exception']===null &&
        $created['sent']===$repo.'/issues' && $created['binding']===[77,'bound'] &&
        $created['auth'] && $created['body']===['title'=>'Clean','body'=>'Details'],$created);
    app()->instance(IssueLedger::class,new IssueLedger(new PDO($file),$repo));
    $updated=exercise(UpdateIssue::class,['id'=>9,'state'=>'closed'],200,$issue(77));
    recordCase('close after reconnect',$updated['exception']===null && $updated['count']===1 &&
        $updated['sent']===$repo.'/issues/77' && $updated['body']===['state'=>'closed'] &&
        $updated['binding']===[77,'bound'],$updated);
    foreach ([
        'already created'=>[CreateIssue::class,9],
        'missing mapping'=>[UpdateIssue::class,404],
        'rejected update replay'=>[UpdateIssue::class,7],
    ] as $label=>[$class,$local]) {
        $result=exercise($class,['id'=>$local,'title'=>'Fixture'],201,$issue(91));
        recordCase($label,$result['count']===0 && $result['exception']===LogicException::class,$result);
    }
    $local=10;
    foreach (['no number'=>[201,['id'=>77]],'string number'=>[201,$issue('91')],
        'wrong status'=>[200,$issue(84)],'server failure'=>[503,[]],'connection loss'=>[0,null],
        'other origin'=>[201,['number'=>88,'url'=>'https://other.invalid/issues/88']],
        'malformed success'=>[201,'{']] as $label=>[$status,$payload]) {
        $local++;
        $d=['id'=>$local,'title'=>'Fixture'];
        $first=exercise(CreateIssue::class,$d,$status,$payload);
        $again=exercise(CreateIssue::class,$d,201,$issue(88));
        recordCase($label,$first['exception']===RuntimeException::class &&
            $first['binding']===[null,'uncertain'] && $again['count']===0 &&
            $again['exception']===LogicException::class,[$first,$again]);
    }
    $wrong=exercise(UpdateIssue::class,['id'=>9,'title'=>'New'],200,$issue(90));
    recordCase('mismatched PATCH identity',$wrong['binding']===[77,'uncertain'] &&
        $wrong['exception']===RuntimeException::class,$wrong);
    $collision=exercise(CreateIssue::class,['id'=>30,'title'=>'New'],201,$issue(77));
    recordCase('mapping collision quarantined',$collision['binding']===[null,'creating'] &&
        $collision['exception']===RuntimeException::class && stateOf(9)===[77,'uncertain'],$collision);
    (new IssueLedger(new PDO($file),$repo))->claim($repo,31,true);
    $busy=exercise(CreateIssue::class,['id'=>31,'title'=>'New'],201,$issue(95));
    recordCase('second worker after claim',$busy['exception']===LogicException::class &&
        $busy['count']===0 && stateOf(31)===[null,'creating'],$busy);
    $_SERVER['GITHUB_REPO']='https://other.invalid/repos/group/test';
    $bad=exercise(CreateIssue::class,['id'=>33,'title'=>'New'],201,$issue(97));
    recordCase('wrong destination',$bad['count']===0 && $bad['exception']===LogicException::class,$bad);
    echo json_encode(['results'=>$results,'laravel'=>Illuminate\Foundation\Application::VERSION,
        'php'=>PHP_VERSION,'sqlite'=>$sql->query('select sqlite_version()')->fetchColumn()], JSON_THROW_ON_ERROR);
}
