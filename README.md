# Customer onboarding agent

This agent takes a new CRM customer from first contact to an active account. It checks for duplicates, fills profile gaps, works out which documents apply, writes the emails, reviews uploads, follows up, and updates the CRM. When it cannot finish safely, it gives a person the case with a specific reason.

This solves option A, new customer onboarding. Everything runs offline on invented data. Email, the business registry, the upload portal, customer replies and the calendar are all simulated.

## Run it

You need Python 3.10 or newer. There are no packages to install.

```
python -m agent demo happy
python -m agent demo exceptions
python -m agent demo recovery
python -m unittest
```

Each demo uses temporary state, so you can repeat it. To keep state and operate the agent yourself:

```
python -m agent run --days 1
python -m agent status
python -m agent run
python -m agent outbox
python -m agent reopen C-107 --email buyer@velvetorchardfoods.example
python -m agent run
```

State lives in `.state`. Delete that folder to start again.

## Successful workflow

Shortened output from `python -m agent demo happy`:

```
[2027-01-04] C-101 Paper Kite Packaging
  plan for active: check_identity > select_documents > send_welcome > wait_for_documents > review_documents > activate
  done: check_identity, unique
  done: select_documents, company_registration, tax_certificate
  done: send_welcome, to accounts@paperkitepackaging.example about company_registration, tax_certificate (opening: template)
  sleep: wait_for_documents, wake on 2027-01-07 or on customer activity

[2027-01-05] C-101 Paper Kite Packaging
  done: review_documents, company_registration accepted
  surprise: expected docs=accepted, observed outstanding
  plan for active: wait_for_documents > review_documents > activate

[2027-01-06] C-101 Paper Kite Packaging
  done: review_documents, tax_certificate accepted
  done: activate, all requirements are met
```

## Exception handling

`python -m agent demo exceptions` runs six customers side by side. Each one breaks the first plan in a different way.

| Customer | What goes wrong | What the agent does | Result |
|---|---|---|---|
| C-102 | The first mailbox bounces, then a licence arrives expired | Switches contact, then asks for that one document again and says why | Active |
| C-103 | The company already has an account under a similar name | Links the record to C-001 and sends nothing | Duplicate |
| C-104 | The bank reference never arrives | Sends three follow ups, three days apart | Handed to a person |
| C-105 | The sector is missing and the registry is down | Asks the customer, then selects documents from the reply | Active |
| C-106 | Mail times out twice, once after the message was accepted | Retries with the same key | Active, one email |
| C-107 | The only contact must not be emailed | Sends nothing | Handed to a person |

This is C-105 changing route after the registry fails:

```
  failed: enrich_profile, registry timed out
  surprise: expected profile=complete, observed incomplete
  plan for active: ask_profile > wait_for_profile > record_profile > select_documents > send_welcome > wait_for_documents > review_documents > activate
```

`python -m agent demo recovery` ends the process after the welcome email is accepted and before the CRM records it. A second process then picks up the case:

```
First process exit code 70. A new process resumes the same state.

recovered: C-101 was interrupted during send_welcome, checking the evidence
  ...
  done: send_welcome, to accounts@paperkitepackaging.example about company_registration, tax_certificate (already sent, not repeated) (opening: template)
```

The outbox still holds one message.

## Architecture

```
          +-------------------- next day or customer activity --------------------+
          v                                                                       |
  observe the evidence  >  plan to the best reachable goal  >  run one action  >  sleep or finish
          ^                                                         |
          +---------------- compare the result with the plan -------+
```

1. **Observe.** The agent rebuilds its facts from the CRM, the portal and the replies before every action.
2. **Plan.** Each action declares what it needs, what it should achieve and what it costs. A search finds the cheapest route to an active account. If none exists, the agent tries to close a duplicate, then to hand off.
3. **Act.** Only the first step runs. The agent then observes again, so a bounce or a rejected document changes the next plan.
4. **Wait.** A waiting case sleeps until its deadline or until the customer does something. Other customers continue meanwhile.

| File in `agent/` | Purpose |
|---|---|
| `planner.py` | Actions, goals and route search |
| `runner.py` | Control loop, action code, retries and recovery |
| `policy.py` | Document rules, validity checks and follow up limits |
| `crm.py` | Customers, task journal, human queue and simulated clock |
| `services.py` | Outbox, registry, portal, faults and customer behaviour |
| `writer.py` | Email templates and optional local drafting |
| `seeds.py` | Synthetic customers |

**Task state.** Every action is journaled as running before it starts, then as done or failed. The rest of the plan is stored too, so `status` can show done, pending and failed work for each customer.

**Recovery.** The CRM and the outside services use separate SQLite files, so a crash can leave them out of step. CRM changes and the task result commit together. Emails carry a stable key, and the outbox returns the original result when a key repeats.

**Simulated customers.** They react only to mail that was delivered. If the agent does not ask for a replacement, the replacement never arrives.

## Optional local model

The default templates need no model. With a model already served by Ollama on this machine, you can let it draft the opening sentences:

```
python -m agent run --local-model MODEL_NAME
```

The model never chooses actions, documents or recipients. Its draft must be JSON with one field, name the customer and contain no links, numbers or promises. Anything else falls back to the template. The code accepts only a loopback address. Tests cover the checks with stand in drafts, and I have not run it against a live model.

## Tests

The 24 tests run the whole agent against real SQLite files. One test crashes the agent after each kind of action and checks that the resumed run ends with the same customer statuses and the same outbox as an uninterrupted run.

```
Ran 24 tests in 25.145s

OK
```

## Design decisions and trade-offs

* **Search instead of a model for planning.** Decisions are repeatable, testable and free to run. The cost is that a new kind of action must be described in code.
* **Optimistic plans.** The agent assumes the next step will work and corrects itself when it does not. This keeps the actions simple, but it plans for failures only after they happen.
* **Replanning after every action.** This is more work than following a fixed list. With 14 actions the search is small.
* **Limits before persistence.** A tool gets three attempts a day for two days. A customer gets three follow ups. After that a person decides.
* **Caution with identity.** A matching registration number closes a duplicate. A matching name or domain alone goes to a person.
* **One worker.** Two agents must not share a state folder. A production version would need case locking.
* **Simulated services.** A real mail provider must support repeat keys, or a crash could send a message twice. Document checks here read the holder and expiry date, not a scanned file.
