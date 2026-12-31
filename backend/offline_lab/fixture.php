<?php
// Hand-reviewed doubles. No autoloader, HTTP, application bootstrap or database.
namespace Offline;
class Request {
    static function get($name) { return $GLOBALS['input']; }
}
namespace App;
#[\AllowDynamicProperties]
class Value {
    public $id;
    public static $records = [];
    public static function where($key, $value) {
        return new class($value) {
            function __construct(private $key) {}
            function first() { return Value::$records[$this->key] ?? null; }
        };
    }
    public static function paginate($size) { return array_values(self::$records); }
    public function save() {
        $GLOBALS['writes'][] = $this->id ?? null;
        if ($GLOBALS['failWrite']) { throw new \RuntimeException('local failure'); }
        self::$records[$this->id] = $this;
    }
}
namespace App\Http\Controllers;
class Controller {}
function view($name, $data = []) { return 'rendered'; }
function curl_init($url) {
    if (count($GLOBALS['urls']) >= 4) { exit(11); }
    $GLOBALS['urls'][] = $url;
    return new \stdClass;
}
function curl_setopt_array($h,$opts) { $GLOBALS['options'][] = $opts; return true; }
function curl_exec($h) {
    $fixture = array_shift($GLOBALS['pages']);
    if (!$fixture) { exit(12); }
    [$h->status,$body] = $fixture;
    return $body;
}
function curl_getinfo($h,$field) {
    if ($field !== CURLINFO_HTTP_CODE || isset($h->closed)) { exit(13); }
    return $h->status;
}
function curl_close($h) { $h->closed=true; $GLOBALS['closed']++; }
