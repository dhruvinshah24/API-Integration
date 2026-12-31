<?php
namespace Tests;

use Illuminate\Foundation\Application;
use Illuminate\Support\Facades\{DB, Route, Http};
use OfflineReview\IssueLedger;

abstract class TestCase extends \Illuminate\Foundation\Testing\TestCase
{
    protected string $repo = 'https://local.invalid/repos/group/test';
    protected string $secret;
    protected string $database;

    public function createApplication()
    {
        $this->traitsUsedByTest = class_uses_recursive(static::class);
        $app = Application::configure('/workspace')->withRouting(web: '/workspace/routes/web.php')
            ->withExceptions(fn ($exceptions) => null)->withMiddleware(fn ($middleware) => null)->create();
        \Illuminate\Routing\Router::macro('githubWebhooks', function ($uri) {
            Route::post($uri, function (\Illuminate\Http\Request $r) {
                $status = app(IssueLedger::class)->receive(
                    $r->getContent(), $r->header('X-Hub-Signature-256', ''),
                    $r->header('X-GitHub-Delivery', ''), $r->header('X-GitHub-Event', '')
                );
                return response()->json(['result'=>$status]);
            });
        });
        $app->make(\Illuminate\Contracts\Console\Kernel::class)->bootstrap();
        return $app;
    }

    protected function setUp(): void
    {
        $this->database = tempnam('/tmp', 'isolated');
        $this->secret = bin2hex(random_bytes(32));
        $_ENV['DB_DATABASE']=$_SERVER['DB_DATABASE']=$this->database;
        $_ENV['GITHUB_REPO']=$_SERVER['GITHUB_REPO']=$this->repo;
        $_ENV['GITHUB_TOKEN']=$_SERVER['GITHUB_TOKEN']='offline-placeholder';
        parent::setUp();
        Http::preventStrayRequests();
        $this->assertSame($this->database, DB::connection()->getDatabaseName());
        foreach (glob('/workspace/database/migrations/*.php') as $file) (require $file)->up();
        (require '/workspace/Schema.php')->up();
        DB::table('statuses')->insert([
            ['id'=>1,'code'=>'open','title'=>'Open'],
            ['id'=>2,'code'=>'closed','title'=>'Closed']
        ]);
        $this->connectLedger();
    }

    protected function connectLedger(): void
    {
        $this->app->instance(IssueLedger::class, new IssueLedger(DB::connection(),$this->repo,$this->secret));
    }
}
