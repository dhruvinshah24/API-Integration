<?php
namespace OfflineReview;

use App\Models\GitIssue;
use Illuminate\Database\Connection;
use Illuminate\Http\Client\Response;
use Illuminate\Support\Facades\Gate;
use LogicException;
use RuntimeException;

/** Offline repository for the two inspected jobs. No calls to the provider. */
final class IssueLedger
{
    private array $leases = [];

    public function __construct(private Connection $db, private string $repo, private string $secret)
    {
        if (!preg_match('~^https://local\.invalid/repos/[\w-]+/[\w.-]+$~D',$repo) || strlen($secret)<32) {
            throw new LogicException('Missing isolated configuration.');
        }
    }

    private function links()
    {
        return $this->db->table('issue_links')->where('repo',$this->repo);
    }

    private function audit(object $link, string $decision, ?string $actor=null, ?string $proof=null): void
    {
        $this->db->table('issue_audit')->insert([
            'link'=>$link->id,'claim'=>$link->claim,'decision'=>$decision,'actor'=>$actor,'evidence'=>$proof
        ]);
    }

    private function localHash(int $id): string
    {
        $issue=GitIssue::query()->lockForUpdate()->findOrFail($id);
        return hash('sha256',json_encode([$issue->title,$issue->body,$issue->status_id], JSON_THROW_ON_ERROR));
    }

    public function claim(string $repo, int $local, bool $create): ?int
    {
        if ($repo!==$this->repo || $local<1 || $this->db->transactionLevel()!==0) {
            throw new LogicException('Wrong repository or transaction boundary.');
        }
        $claim=bin2hex(random_bytes(16));
        $result=$this->db->transaction(function () use ($create,$local,$claim) {
            $attrs=['state'=>$create?'creating':'changing','claim'=>$claim,'local_hash'=>$this->localHash($local)];
            if ($create) {
                $count=$this->db->table('issue_links')->insertOrIgnore(
                    $attrs+['repo'=>$this->repo,'local'=>$local]
                );
            } else {
                $count=$this->links()->where('local',$local)->where('state','bound')
                    ->whereNotNull('number')->whereNotNull('remote')->update($attrs);
            }
            if ($count!==1) throw new LogicException('Duplicate, unresolved or missing identity.');
            $row=$this->links()->where('claim',$claim)->first();
            $this->audit($row,$row->state);
            return $row->number;
        });
        $this->leases[$local]=$claim;
        return $result;
    }

    private function valid(mixed $data): bool
    {
        if (!is_array($data) || !is_int($data['number']??null) || $data['number']<1 ||
            !is_int($data['id']??null) || $data['id']<1 ||
            ($data['url']??null)!==$this->repo.'/issues/'.$data['number'] ||
            !is_string($data['title']??null) || trim($data['title'])==='' ||
            !array_key_exists('body',$data) || ($data['body']!==null && !is_string($data['body'])) ||
            !in_array($data['state']??null,['open','closed'],true) ||
            !is_string($data['updated_at']??null)) return false;
        $stamp=strtotime($data['updated_at']);
        return $stamp!==false && $stamp>0 && gmdate('Y-m-d\TH:i:s\Z',$stamp)===$data['updated_at'];
    }

    private function projection(array $data): array
    {
        return ['remote'=>$data['id'],'number'=>$data['number'],'clock'=>strtotime($data['updated_at']),
            'remote_hash'=>hash('sha256',json_encode([$data['title'],$data['body'],$data['state']], JSON_THROW_ON_ERROR))];
    }

    private function consistent(object $row,array $data): bool
    {
        $p=$this->projection($data);
        return ($row->remote===null || ($row->remote===$p['remote'] && $row->number===$p['number'])) &&
            ($row->clock===null || $p['clock']>$row->clock ||
             ($p['clock']===$row->clock && $row->remote_hash===$p['remote_hash']));
    }

    public function finish(int $local, ?int $expected, ?Response $result): void
    {
        $lease=$this->leases[$local]??null;
        unset($this->leases[$local]);
        if (!$lease) throw new LogicException('Missing claim.');
        $ok=$this->db->transaction(function () use ($lease,$local,$expected,$result) {
            $q=$this->links()->where('local',$local)->where('claim',$lease)
                ->where('number',$expected)->where('state',$expected===null?'creating':'changing');
            $row=(clone $q)->lockForUpdate()->first();
            if (!$row) throw new LogicException('Stale worker.');
            $data=$result?->json();
            $accepted=$result?->status()===($expected===null?201:200) && $this->valid($data)
                && $this->consistent($row,$data) && $row->local_hash===$this->localHash($local);
            if ($accepted) {
                $issue=GitIssue::findOrFail($local);
                $accepted=[$issue->title,$issue->body,$issue->state]===[$data['title'],$data['body'],$data['state']];
            }
            $state=$accepted?'bound':($result?->status()===422?'rejected':'uncertain');
            $attrs=['state'=>$state]+($accepted?$this->projection($data):[]);
            if ($q->update($attrs)!==1) throw new RuntimeException('Concurrent update.');
            $this->audit($row,$state);
            return $accepted;
        });
        if (!$ok) throw new RuntimeException('Write unconfirmed. Reconciliation required.');
    }

    /** Manual recovery requires an authenticated policy decision and fresh positive evidence. */
    public function reconcile(int $local, string $claim, array $data, string $evidence): void
    {
        Gate::authorize('reconcile-issue',[$this->repo,$local]);
        $actor=auth()->id();
        if (!$actor || !preg_match('/^[a-f0-9]{64}$/D',$evidence) || !$this->valid($data)) {
            throw new LogicException('Missing authenticated evidence.');
        }
        $this->db->transaction(function () use ($local,$claim,$data,$actor,$evidence) {
            $q=$this->links()->where('local',$local)->where('claim',$claim)
                ->whereIn('state',['uncertain','rejected','creating','changing']);
            $row=(clone $q)->lockForUpdate()->first();
            if (!$row || !$this->consistent($row,$data) || $this->localHash($local)!==$row->local_hash) {
                throw new LogicException('Reconciliation conflict.');
            }
            $receipt=$this->db->table('issue_events')->where('repo',$this->repo)
                ->where('digest',$evidence)->where('number',$data['number'])
                ->where('snapshot',hash('sha256',json_encode($this->projection($data), JSON_THROW_ON_ERROR)))
                ->whereIn('decision',['unbound','busy'])->lockForUpdate()->first();
            if (!$receipt) throw new LogicException('Verified delivery evidence required.');
            $this->checkContent($local,$data);
            if ($q->update(['state'=>'bound']+$this->projection($data))!==1) throw new LogicException();
            $this->db->table('issue_events')->where('id',$receipt->id)->update(['decision'=>'reconciled']);
            $this->audit($row,'reconciled',(string)$actor,$evidence);
        });
    }

    private function checkContent(int $local,array $data): void
    {
        $issue=GitIssue::findOrFail($local);
        if ([$issue->title,$issue->body,$issue->state]!==[$data['title'],$data['body'],$data['state']]) {
            throw new LogicException('Content differs from the local issue.');
        }
    }

    public function receive(string $raw, string $signature, string $delivery, string $event): string
    {
        abort_unless(strlen($raw)<=262144 && hash_equals('sha256='.hash_hmac('sha256',$raw,$this->secret),$signature),403);
        $payload=json_decode($raw,true);
        $data=$payload['issue']??null;
        $action=$payload['action']??null;
        abort_unless($event==='issues' && preg_match('/^[A-Za-z0-9-]{1,100}$/D',$delivery)
            && ($payload['repository']['url']??null)===$this->repo
            && in_array($action,['opened','edited','closed','reopened','deleted'],true)
            && $this->valid($data) && !isset($data['pull_request'])
            && ($action!=='closed'||$data['state']==='closed')
            && (!in_array($action,['opened','reopened'],true)||$data['state']==='open'),422);
        $hash=hash('sha256',$raw);
        return $this->db->transaction(function () use ($data,$action,$delivery,$hash) {
            $events=$this->db->table('issue_events')->where('repo',$this->repo);
            $insert=$this->db->table('issue_events')->insertOrIgnore([
                'repo'=>$this->repo,'delivery'=>$delivery,'number'=>$data['number'],
                'digest'=>$hash,'decision'=>'pending',
                'snapshot'=>$action==='deleted'?null:hash('sha256',json_encode($this->projection($data),JSON_THROW_ON_ERROR))
            ]);
            $receipt=(clone $events)->where('delivery',$delivery)->lockForUpdate()->first();
            if (!$insert) {
                if ($receipt && $receipt->digest!==$hash) abort(409);
                if (!$receipt || !in_array($receipt->decision,['unbound','busy'],true)) return 'duplicate';
            }
            $decision=$this->apply($data,$action);
            $events->where('id',$receipt->id)->update(['decision'=>$decision]);
            return $decision;
        });
    }

    private function apply(array $data,string $action): string
    {
        $link=$this->links()->where('number',$data['number'])->lockForUpdate()->first();
        if (!$link) return 'unbound';
        if ($link->remote!==$data['id']) return 'conflict';
        if ($link->state==='deleted') return 'tombstone';
        if ($link->state!=='bound') return 'busy';
        $next=$this->projection($data);
        if ($next['clock']<$link->clock) return 'stale';
        if ($next['clock']===$link->clock) {
            return $link->remote_hash===$next['remote_hash'] && $action!=='deleted'?'same':'conflict';
        }
        if ($this->localHash($link->local)!==$link->local_hash) return 'conflict';
        $issue=GitIssue::findOrFail($link->local);
        if ($action==='deleted') {
            $issue->delete();
            $next['state']='deleted';
        } else {
            $status=$this->db->table('statuses')->where('code',$data['state'])->sole();
            $issue->update(['title'=>$data['title'],'body'=>$data['body'],'status_id'=>$status->id]);
            $next['local_hash']=$this->localHash($link->local);
        }
        if ($this->links()->where('id',$link->id)->where('state','bound')
            ->where('claim',$link->claim)->update($next)!==1) throw new LogicException('Conflict.');
        $this->audit($link,'webhook-'.$action);
        return 'applied';
    }
}
