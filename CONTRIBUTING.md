# Contributing

Bug reports, ideas, and code are welcome.

## Bugs and ideas

[Open an issue](https://github.com/kashcotton/Nowheard/issues). For a bug, say how you run Nowheard, what you did, and what happened. Remove tokens, cookies, and passwords from anything you paste.

## Code

1. For anything bigger than a small fix, open an issue first so we can agree on the idea.
2. Keep each pull request to one change, and add a test for it.
3. Run the tests before you send it:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
PYTHONPATH=server .venv/bin/python -m unittest discover -s tests
```

## Who owns your code

You keep the copyright to what you write. By opening a pull request, you confirm that:

- You wrote the code, or you have the right to contribute it.
- It can be released under Nowheard's license, [GPLv3](LICENSE).
- Kash Cotton, who maintains Nowheard, may also release it under other licenses, now or later, including as part of a paid hosted version.

Versions already released under GPLv3 stay available under GPLv3.
