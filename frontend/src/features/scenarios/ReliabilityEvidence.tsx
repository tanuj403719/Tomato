import type { ReactNode } from "react";
import { Fact, FactList } from "@/components/common/FactList";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { countOf } from "@/features/operations/operationsTexts";
import { reliability, type CrashResult } from "@/features/scenarios/reliability";
import { formatDate } from "@/lib/format";

/** An idea that keeps orders safe, and the test that has proven it. */
interface Topic {
  title: string;
  /** How it works, in simple words. */
  idea: string;
  /** What was broken on purpose. */
  experiment: string;
  results: { name: string; value: ReactNode }[];
}

/** Results that every crash has. */
function describeCrash({
  seconds_until_recovered,
  messages_in_redis,
  dispatch_jobs,
  rule_violations,
}: CrashResult) {
  return [
    { name: "Work continued after", value: `${seconds_until_recovered} s` },
    { name: "Messages in Redis", value: messages_in_redis },
    { name: "Searches for a rider", value: dispatch_jobs },
    { name: "Broken rules", value: rule_violations },
  ];
}

const { outages, crashes, machine } = reliability;
const redis = outages.results.redis_killed;
/** The orders of all tests in which a program was killed or a message was lost. */
const deliveries = Object.values(crashes.results);

const TOPICS: Topic[] = [
  {
    title: "Transactional outbox",
    idea: "The API writes the READY status and a note “tell dispatch about it” into the same PostgreSQL transaction, like a letter and its entry in the outbox book. A second program, the publisher, carries the notes to Redis. If it falls over, the note is still in the book.",
    experiment:
      "The publisher was killed after it had taken a note, and before Redis had the message. Then a new publisher was started.",
    results: describeCrash(crashes.results.publisher_before_sending),
  },
  {
    title: "Redis failure recovery",
    idea: "Redis carries messages and positions, but PostgreSQL owns the truth. While Redis is gone, orders are still accepted and their events wait. Only what needs Redis itself, such as sending a location or accepting an offer, answers “try again”.",
    experiment: `Redis was killed for ${redis.outage_seconds} s while orders kept arriving.`,
    results: [
      {
        name: "New orders during the failure",
        value: `${redis.orders.worked} of ${redis.orders.attempted} accepted`,
      },
      { name: "API healthy again after", value: `${redis.seconds_until_healthy} s` },
      {
        name: "All waiting work done after",
        value: `${redis.seconds_until_no_backlog} s`,
      },
      { name: "Broken rules", value: redis.rule_violations },
    ],
  },
  {
    title: "Duplicate stream messages",
    idea: "If the publisher dies just after sending, nobody has noted that the message is out. The next publisher sends it again. That is on purpose: twice is harmless, never would be terrible. PostgreSQL allows only one search per order, so the second copy changes nothing.",
    experiment:
      "The publisher was killed after Redis had the message, and before this was noted.",
    results: describeCrash(crashes.results.publisher_after_sending),
  },
  {
    title: "Worker restart recovery",
    idea: "A message counts as done only when the dispatch worker confirms it, and that happens after the work is stored. A message without a confirmation is handed to the next worker after a while, like a parcel that nobody has signed for.",
    experiment:
      "The worker was killed after it had stored its work, and before it confirmed the message.",
    results: describeCrash(crashes.results.worker_before_confirming),
  },
  {
    title: "Lost-event reconciliation",
    idea: "Redis keeps messages in memory, so a crash can lose the newest ones although they were sent. Every now and then, the worker therefore compares: is there a READY order in PostgreSQL that has no search? If so, it creates the search itself.",
    experiment: "The message was deleted from Redis before any worker had read it.",
    results: describeCrash(crashes.results.message_lost),
  },
];

/** One idea with its experiment and the measured results. */
function TopicCard({ topic: { title, idea, experiment, results } }: { topic: Topic }) {
  return (
    <Card aria-label={title} className="flex flex-col">
      <CardHeader>
        <CardTitle className="text-lg">{title}</CardTitle>
        <Badge>Historical result</Badge>
      </CardHeader>
      <div className="flex grow flex-col p-5 text-sm">
        <p className="grow text-muted-foreground">{idea}</p>
        <p className="mt-4">
          <span className="font-medium">What was broken:</span> {experiment}
        </p>
        <FactList className="mt-2">
          {results.map(({ name, value }) => (
            <Fact key={name} name={name}>
              {value}
            </Fact>
          ))}
        </FactList>
      </div>
    </Card>
  );
}

/**
 * Explains what happens when a part of the system breaks, with results of earlier tests.
 *
 * There is deliberately no button here. All visitors share the servers, so nobody may switch one of
 * them off. The failures were caused on an isolated copy of the system.
 */
export function ReliabilityEvidence() {
  return (
    <section aria-labelledby="reliability-title" className="mt-12">
      <h2 id="reliability-title" className="text-2xl font-semibold">
        And when something breaks?
      </h2>
      <p className="mt-2 max-w-prose text-muted-foreground">
        These failures cannot be started here, because all visitors share the same
        servers. They were caused on an isolated copy of the system on{" "}
        {formatDate(crashes.tested_at)}. You see the stored results of that test, not live
        numbers.
      </p>
      <div className="mt-5 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {TOPICS.map((topic) => (
          <TopicCard key={topic.title} topic={topic} />
        ))}
      </div>
      <p className="mt-4 max-w-prose text-sm text-muted-foreground">
        Measured on one laptop ({machine.processor}, {machine.memory_gib} GiB). Except for
        the failure of Redis, the tests ran with shortened waiting times, so a real
        recovery takes longer: a program could keep its work to itself for{" "}
        {crashes.lease_seconds} s instead of 30 s, and a missing search was noticed after{" "}
        {crashes.reconcile_seconds} s instead of 60 s. In the end,{" "}
        {deliveries.filter(({ is_delivered }) => is_delivered).length} of{" "}
        {countOf(deliveries.length, "order")} in these tests were delivered.
      </p>
    </section>
  );
}
