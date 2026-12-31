<?php
namespace {
    require '/opt/iap/laravel/vendor/autoload.php';

    use Illuminate\Container\Container;
    use Illuminate\Http\Client\Factory;
    use Illuminate\Support\Facades\Facade;
    use Illuminate\Support\Facades\Http;

    $app = Container::getInstance();
    $app->instance('config', new Illuminate\Config\Repository());
    $app->instance('log', new Illuminate\Log\Logger(new Psr\Log\NullLogger()));
    Facade::setFacadeApplication($app);
    $db = new PDO('sqlite::memory:');
    $db->exec('CREATE TABLE settings (k TEXT PRIMARY KEY, v TEXT NOT NULL)');
    $results = [];
    function setupHttp(): Factory {
        $client = new class extends Factory {
            protected function newPendingRequest() {
                $request = parent::newPendingRequest();
                $request->setHandler(new GuzzleHttp\Handler\MockHandler());
                return $request;
            }
        };
        app()->instance(Factory::class, $client);
        Http::swap($client);
        $client->preventStrayRequests();
        return $client;
    }
    function recordCase(string $name, bool $pass, array $evidence): void {
        global $results;
        if (isset($results[$name])) throw new LogicException('Duplicate probe');
        $results[$name] = ['pass'=>$pass, 'evidence'=>$evidence];
    }
    function simulate(string $name, callable $run): ?string {
        try {
            $run();
            return null;
        } catch (Throwable $e) {
            return get_class($e);
        }
    }
}
namespace App\Services {
    class AppSettings {
        public function set(string $key, mixed $value): void {
            global $db;
            $db->prepare('INSERT OR REPLACE INTO settings VALUES (?,?)')
                ->execute([$key,json_encode($value, JSON_THROW_ON_ERROR)]);
        }
        public function get(string $key): mixed {
            global $db;
            $q = $db->prepare('SELECT v FROM settings WHERE k=?');
            $q->execute([$key]);
            return json_decode($q->fetchColumn() ?: 'null', true);
        }
    }
    class DownloadedUpdate {}
}
namespace App\Models {
    class StravaAccount {public $access_token = 'offline-placeholder';}
}
namespace App\Services\Strava {
    class StravaTokenService {
        public function ensureValidToken($account) {return $account;}
    }
    function sleep(int $delay): int {return 0;}
}
// REVIEWED_CLASSES
namespace {
    use Illuminate\Support\Facades\Http;
    use App\Services\UpdateChecker;
    use App\Services\AppSettings;
    use App\Services\Strava\StravaApiService;
    use App\Services\Strava\StravaTokenService;
    use App\Models\StravaAccount;

    set_error_handler(function ($severity, $message) {
        if (($severity & (E_WARNING|E_NOTICE)) !== 0) throw new ErrorException('PHP diagnostic');
        return false;
    });
    // A minimal assertion adapter runs one inspected upstream test closure.
    function it($name, $fn) { $fn(); recordCase('upstream release check',true,[$name]); }
    function expect($actual) {
        return new class ($actual) {
            public function __construct(private $value) {}
            public function toBe($v) {
                if ($this->value !== $v) throw new LogicException('Unexpected value');
                return $this;
            }
            public function toBeTrue() {return $this->toBe(true);}
            public function toStartWith($s) {
                if (!str_starts_with($this->value,$s)) throw new LogicException('Prefix');
                return $this;
            }
            public function and($v) {return expect($v);}
        };
    }
    setupHttp();
    // REVIEWED_TEST
    $valid=['tag_name'=>'v1','html_url'=>'https://example.invalid/view','name'=>null];
    $svc=app(UpdateChecker::class);
    foreach ([
        'valid nullable name'=>[$valid,200,null],
        'tag missing'=>[array_diff_key($valid,['tag_name'=>null]),200,UnexpectedValueException::class],
        'tag wrong type'=>[['tag_name'=>[]]+$valid,200,UnexpectedValueException::class],
        'malformed release'=>['{',200,UnexpectedValueException::class],
        'wrong status'=>[$valid,202,UnexpectedValueException::class],
        'no release'=>[[],404,null],
        'server failure'=>[[],500,Illuminate\Http\Client\RequestException::class],
    ] as $name=>[$payload,$code,$expected]) {
        $client=setupHttp();
        $client->fake(['*'=>Http::response($payload,$code)]);
        app(AppSettings::class)->set(UpdateChecker::LATEST_RELEASE,['version'=>'old']);
        $error=simulate($name,fn()=>$svc->check());
        $cached=$svc->latestRelease()['version']??null;
        $wanted=$code===404?null:($expected?'old':'1');
        recordCase($name,$error===$expected && $cached===$wanted && count($client->recorded())===1,
            ['exception'=>$error,'cachedVersion'=>$cached,'status'=>$code]);
    }
    $sync=new StravaApiService(new StravaTokenService());
    $account=new StravaAccount();
    $stamp=Carbon\Carbon::createFromTimestamp(1000);
    $list=array_fill(0,100,['id'=>10]);
    foreach ([
        'nonempty list'=>[[[['id'=>10]]],200,null,1],
        'empty list'=>[[[]],200,null,0],
        'bad json'=>[['{'],200,UnexpectedValueException::class,0],
        'object not list'=>[['{}'],200,UnexpectedValueException::class,0],
        'invalid second page'=>[[$list,'{'],200,UnexpectedValueException::class,0],
        'second page'=>[[$list,[['id'=>11]]],200,null,101],
        'expired token'=>[[[]],401,App\Exceptions\Strava\StravaTokenExpiredException::class,0],
        'rate limit'=>[array_fill(0,4,[]),429,App\Exceptions\Strava\StravaRateLimitException::class,0],
        'upstream failed'=>[[[]],503,App\Exceptions\Strava\StravaApiException::class,0],
    ] as $name=>[$pages,$status,$expected,$num]) {
        $client=setupHttp();
        $seq=Http::sequence();
        foreach ($pages as $payload) $seq->push($payload,$status);
        $client->fake(['*'=>$seq]);
        $items=null;
        $db->exec("DELETE FROM settings WHERE k='checkpoint'");
        $error=simulate($name,function()use($sync,$account,$stamp,&$items){
            $items=$sync->fetchActivities($account,$stamp)->count();
            app(AppSettings::class)->set('checkpoint','complete');
        });
        $match=count($client->recorded())===count($pages);
        foreach ($client->recorded() as $ix=>[$req]) {
            parse_str(parse_url($req->url(), PHP_URL_QUERY),$query);
            $match=$match && $req->method()==='GET' && $req->hasHeader('Authorization')
              && (int)$query['per_page']===100 && (int)$query['after']===1000
              && (int)$query['page']===($status===429?1:$ix+1) && !isset($query['before']);
        }
        $advanced=app(AppSettings::class)->get('checkpoint')==='complete';
        recordCase($name,$match && $error===$expected && ($expected ? !$advanced : $items===$num && $advanced),
            ['exception'=>$error,'count'=>$items,'requests'=>count($client->recorded()),
             'queryAndAuth'=>$match,'fixtureCheckpoint'=>$advanced]);
    }
    // Laravel 9 source running on a Laravel 13 compatibility harness.
    $_SERVER['GITHUB_REPO']='https://local.invalid/repos/group/test';
    $_SERVER['GITHUB_TOKEN']='offline-placeholder';
    $db->exec('CREATE TABLE bindings (local_id INTEGER PRIMARY KEY, remote_number INTEGER UNIQUE)');
    $db->exec('INSERT INTO bindings VALUES (7,42)');
    $rid=$db->query('SELECT remote_number FROM bindings WHERE local_id=7')->fetchColumn();
    foreach (['POST'=>App\Jobs\CreateIssue::class,'PATCH'=>App\Jobs\UpdateIssue::class] as $method=>$job) {
        $client=setupHttp();
        $client->fake(['*'=>Http::response(['error'=>'invalid'],422)]);
        $error=simulate($method,fn()=>(new $job(['id'=>7,'title'=>'Fixture']))->handle());
        $request=$client->recorded()->sole()[0];
        if ($request->method()!==$method) throw new LogicException('Unexpected method');
        recordCase("reject $method 422",$error!==null,['exception'=>$error,'http'=>422]);
        if ($method==='PATCH') {
            $sent=(int)basename($request->url());
            recordCase('remote number',$sent===$rid,['sent'=>$sent,'expected'=>$rid]);
        }
    }
    // GUZZLE_PROBE
    echo json_encode(['laravel'=>Illuminate\Foundation\Application::VERSION,
      'php'=>PHP_VERSION,'sqlite'=>$db->query('select sqlite_version()')->fetchColumn(),
      'results'=>$results], JSON_THROW_ON_ERROR);
}
