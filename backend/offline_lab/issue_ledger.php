<?php
namespace OfflineReview {
    /** Offline prerequisite. Requires an independently provisioned PDO and trusted repository. */
    final class IssueLedger
    {
        public function __construct(private \PDO $db, private string $repository) {}

        public function claim(string $repository, int $local, bool $create): ?int
        {
            if ($local < 1 || $repository !== $this->repository || $repository === ''
                || !str_starts_with($repository, 'https://') || $this->db->inTransaction()) {
                throw new \LogicException('Unverified repository or local identity.');
            }
            $q = $this->db->prepare($create
                ? "INSERT INTO bindings(repo,local_id,state) VALUES (?,?,'creating') ON CONFLICT DO NOTHING"
                : "UPDATE bindings SET state='changing' WHERE repo=? AND local_id=?
                   AND state='bound' AND remote_number IS NOT NULL");
            $q->execute([$repository,$local]);
            if ($q->rowCount() !== 1) {
                throw new \LogicException('Missing binding or prior attempt. Reconcile first.');
            }
            if ($create) return null;
            $key = $this->db->prepare("SELECT remote_number FROM bindings
                WHERE repo=? AND local_id=? AND state='changing'");
            $key->execute([$repository,$local]);
            $number = $key->fetchColumn();
            if (!is_int($number) || $number < 1) throw new \LogicException('Invalid binding.');
            return $number;
        }

        public function finish(int $local, ?int $expected, ?\Illuminate\Http\Client\Response $result): void
        {
            $number = null;
            $state = 'uncertain';
            if ($result !== null) {
                $status = $result->status();
                if ($status === 422) {
                    $state = 'rejected';
                } elseif ($status === ($expected === null ? 201 : 200)) {
                    $data = json_decode($result->body());
                    if (is_object($data) && is_int($data->number ?? null) && $data->number > 0
                        && ($expected === null || $data->number === $expected)
                        && ($data->url ?? null) === $this->repository.'/issues/'.$data->number) {
                        $number = $data->number;
                        $state = 'bound';
                    }
                }
            }
            $q = $this->db->prepare("UPDATE bindings SET state=?,remote_number=coalesce(?,remote_number)
                WHERE repo=? AND local_id=? AND state=? AND remote_number IS ?");
            try {
                $q->execute([$state,$number,$this->repository,$local,
                    $expected === null ? 'creating' : 'changing',$expected]);
            } catch (\PDOException) {
                // A collision leaves the outstanding claim in place, never alias two records.
                throw new \RuntimeException('Identity collision or persistence failure. Reconcile.');
            }
            if ($q->rowCount() !== 1 || $state !== 'bound') {
                throw new \RuntimeException('Write unconfirmed. Reconcile before retry.');
            }
        }
    }
}
