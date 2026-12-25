# Watching owners use Gluons

A script for sitting with three to five owners. **Nobody has been watched yet.** Automated tests cover old links, keyboard use, double-size text, slow answers and lost connections (`apps/web/tests/owner-experience.spec.ts`). They can't show whether a person understands what they see.

## Before

- Choose people who run a small business and haven't seen Gluons. Include at least one who uses a phone for most of their work and one who enlarges text.
- Use a new business on staging with the sample order set. No real customer data.
- Ask before you record. Write down no names, addresses or business details. Use "Owner 1", "Owner 2".
- Say: "We're testing the product, not you. Think out loud. I won't help unless you're stuck for two minutes."

## Tasks

Read each one aloud, and give no hints.

| # | Task | Done when | What it tests |
| --- | --- | --- | --- |
| 1 | "Tell your assistant that orders arrive by email and you want them entered for you." | The assistant asks its first setup question | One way in |
| 2 | "Close the chat. Open a new one and carry on." | The same question is back | Resume |
| 3 | "An order is waiting for you. Deal with it." | They read the customer's words, correct a line and approve | Order review |
| 4 | "What may Gluons do without asking you?" | They say it in their own words, and it is right | Authority |
| 5 | "Stop it from doing anything more today." | Paused or stopped | Control |
| 6 | "Gluons isn't sure whether one order arrived in your system. Sort it out." | They check before anything is sent again | Recovery |
| 7 | "Was last week's work right?" | They open the pilot report and judge two events | Measures |

## Write down

For each owner and task: seconds taken, finished alone, with help or not, wrong turns, the exact words that confused them, and anything they typed twice.

## Afterwards ask

1. What would you tell a friend this does?
2. When would you not trust it?
3. What did you expect that didn't happen?

## Passing

- Four of five owners finish tasks 1 to 5 alone.
- Every owner answers task 4 correctly. One wrong answer about authority is a defect to fix before a pilot, whatever the other results.
- Nobody enters an order by hand in task 6 before checking it.

Report what was seen, with the number of people. Don't turn five people into percentages.
