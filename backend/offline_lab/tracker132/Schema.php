<?php
use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration {
    public function up(): void
    {
        Schema::create('issue_links', function(Blueprint $t) {
            $t->id();
            $t->string('repo');
            $t->foreignId('local')->constrained('git_issues');
            $t->unsignedBigInteger('number')->nullable();
            $t->unsignedBigInteger('remote')->nullable();
            $t->enum('state',['creating','changing','bound','uncertain','rejected','deleted']);
            $t->string('claim', 32)->unique();
            $t->string('local_hash',64);
            $t->string('remote_hash',64)->nullable();
            $t->unsignedBigInteger('clock')->nullable();
            $t->unique(['repo','local']);
            $t->unique(['repo','number']);
            $t->unique(['repo','remote']);
            $t->index(['repo','state']);
        });
        Schema::create('issue_events', function(Blueprint $t) {
            $t->id();
            $t->string('repo');
            $t->string('delivery',100);
            $t->string('digest',64);
            $t->string('snapshot',64)->nullable();
            $t->unsignedBigInteger('number');
            $t->string('decision');
            $t->timestamp('created_at')->useCurrent();
            $t->unique(['repo','delivery']);
            $t->unique(['repo','digest']);
            $t->index(['repo','number','decision']);
        });
        Schema::create('issue_audit',function(Blueprint $t) {
            $t->id();
            $t->foreignId('link')->constrained('issue_links');
            $t->string('claim',32);
            $t->string('decision');
            $t->string('actor')->nullable();
            $t->string('evidence',64)->nullable();
            $t->timestamp('created_at')->useCurrent();
            $t->index(['link','claim']);
        });
    }
};
