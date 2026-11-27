"""Local connection to the dedicated official-ledger browser window."""
import itertools
import json
import requests
import websocket


class CDP:
    def __init__(self, port=9229, timeout=10):
        session = requests.Session()
        session.trust_env = False
        try:
            targets = session.get(f'http://127.0.0.1:{port}/json/list', timeout=timeout).json()
        finally:
            session.close()
        official_hosts = ('https://act.mihoyo.com/', 'https://user.mihoyo.com/',
                          'https://account.mihoyo.com/', 'https://www.miyoushe.com/')
        target = next(t for t in targets if t.get('type') == 'page'
                      and t.get('url', '').startswith(official_hosts))
        self.ws = websocket.create_connection(target['webSocketDebuggerUrl'],
                                             origin=f'http://localhost:{port}', timeout=timeout,
                                             http_no_proxy=['127.0.0.1', 'localhost'])
        self.ids = itertools.count(1)

    def call(self, method, params=None):
        call_id = next(self.ids)
        self.ws.send(json.dumps({'id': call_id, 'method': method, 'params': params or {}}))
        while True:
            result = json.loads(self.ws.recv())
            if result.get('id') == call_id:
                if 'error' in result:
                    raise RuntimeError(result['error'])
                return result.get('result', {})

    def evaluate(self, expression):
        result = self.call('Runtime.evaluate', {'expression': expression,
                            'returnByValue': True, 'awaitPromise': True})
        if result.get('exceptionDetails'):
            raise RuntimeError(result['exceptionDetails'].get('text', 'JavaScript error'))
        return result.get('result', {}).get('value')

    def close(self):
        self.ws.close()


if __name__ == '__main__':
    client = CDP()
    try:
        print('Official account browser connection is ready.')
    finally:
        client.close()
