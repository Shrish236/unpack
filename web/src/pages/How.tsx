import { Head, Link, Panel } from "../ui";
import { FoundByChip } from "./Findings";

/** How Unpack comes to its results, once for all. The other pages show only what is about one session or repository. */
export const How = () => (
  <main className="wrap page">
    <Head title="How Unpack works">From the log of a session to a change of your rules, step by step.</Head>
    <Panel title="The steps">
      <ol className="bullets">
        <li><b>On your computer:</b> Unpack reads the log that your agent keeps, removes passwords and keys, and runs the fixed checks. Then an AI reads the session, through your own sign-in and within your daily credit limit.</li>
        <li><b>On the server:</b> code counts what happens again across the sessions of a repository, and an AI looks for what lies underneath.</li>
        <li><b>With you:</b> you read the suggested change, edit it and open a pull request. Unpack never merges. After the merge it compares the sessions before and after.</li>
      </ol>
    </Panel>
    <Panel title="Who finds a problem">
      <dl className="facts">
        <dt><FoundByChip by="check" /></dt><dd>A rule in Unpack's code that reads the session log, for example "the same command failed three times with no change between". It uses no AI and gives the same answer every time, but it can't know your reasons.</dd>
        <dt><FoundByChip by="tier1" /></dt><dd>An AI reads the session turn by turn. It says why each finding of the fixed checks happened, and takes back those that a check got wrong. It also looks for what code can't see: a broken condition, work left undone without a word, a shortcut, an ignored error, wasted work, a wrong assumption, a risky action or a false claim.</dd>
        <dt><FoundByChip by="tier2" /></dt><dd>An AI looks at the whole session and compares the result with the request. It finds what shows only across turns, and says which loaded rules and skills had nothing to do with the work, and which skills the agent should have loaded but didn't.</dd>
        <dt><span className="chip">Repository · Tier 3</span></dt><dd>An AI reads the results of many sessions, not their full text. It describes what they have in common, looks for what lies underneath a repeated problem, and writes the suggested change.</dd>
      </dl>
      <p className="quiet">What an AI finds needs an event in the log as proof, and most of it a second reading that agrees. It can still be wrong. "Not a problem" takes a result out of every count.</p>
    </Panel>
    <Panel title="When something counts as repeated">
      <ul className="bullets">
        <li><b>What keeps going wrong:</b> a clear problem, normally from 3 sessions on, or from 2 if it was costly.</li>
        <li><b>Small things that add up:</b> no problem by itself. It also needs a tenth of all sessions, because in a large repository a few of them are chance.</li>
        <li><b>Maybe a problem:</b> a fixed check asks a question that no AI review has answered yet.</li>
        <li>Results that had a good reason, or that a review took back, are not counted.</li>
      </ul>
    </Panel>
    <Panel title="What lies underneath a repeated problem">
      <p>"People have to correct the agent" can happen in ten sessions for ten reasons. So Tier 3 says in a few words what each case was about, and puts cases with the same cause together. Every case has one place, and code works out the shares:</p>
      <ul className="bullets">
        <li><b>Repeated:</b> the same cause was seen in at least 2 of the cases. This is where one change helps most.</li>
        <li><b>Happened once:</b> the case had a cause of its own.</li>
        <li><b>Unclear:</b> the evidence doesn't tell the cause.</li>
      </ul>
      <p className="quiet">If the cases have nothing in common, Unpack says so. The newest 40 cases are read, and again after a fifth more.</p>
    </Panel>
    <Panel title="Rules and skills that are loaded without need">
      <p>Each loaded file takes up part of the agent's context. In each session Tier 2 names the longer files whose subject had nothing to do with the work. General rules, short files, and files whose commands or paths turned up in the session are left out.
        A file is listed for a repository when it was not needed in at least half of the sessions that loaded it. The suggested change is to its header, so that it loads for certain files or by its description.</p>
    </Panel>
    <Panel title="Subagents">
      <p>When an agent sends off subagents, they are shown inside its session, with their task, result and changed files. All of them together count as one session, and their cost belongs to it.</p>
      <p>Kiro gives some subagents a session of their own. Those are reviewed like any other, and their problems count for the session that started them. Of the others Kiro keeps only the steps, which are shown but not reviewed on their own.</p>
    </Panel>
    <Panel title="Rules that code can check">
      <p>A rule like "Never run <code>x</code>" or "Don't edit <code>path/</code>" can be checked exactly in every session. A rule like "Keep functions short" can't, so only the AI review looks at it. The page of a repository shows how many rules of each file are of the first kind.</p>
    </Panel>
    <Panel title="What Unpack does not know">
      <ul className="bullets">
        <li>What is unknown is shown as unknown, never as zero.</li>
        <li>A session is "proven by tests" only if code saw them pass after the last change. No AI can say that.</li>
        <li>The checks are new, and their accuracy has not been measured on enough sessions yet.</li>
        <li>Before and after are compared only when there are enough sessions on both sides.</li>
      </ul>
      <p><Link className="link" href="/">Go to my sessions</Link></p>
    </Panel>
  </main>
);
