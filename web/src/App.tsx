import { page, readKey, type DataSource, type DemoInfo } from "./api";
import { formatTime } from "./format";
import { ComparePage } from "./pages/ComparePage";
import { RunPage } from "./pages/RunPage";
import { RunsPage } from "./pages/RunsPage";
import { TimelinePage } from "./pages/TimelinePage";
import { href, useRoute, type Route } from "./router";
import { DataContext } from "./ui";

export function App({ source, demo = null }: { source: DataSource; demo?: DemoInfo | null }) {
  const route = useRoute();
  return (
    <DataContext.Provider value={source}>
      <header className="topbar">
        <a className="brand" href={href.runs()}>
          AgentClearance
        </a>
        <span className="muted">release gate for tool-using AI agents</span>
        {readKey.get() && (
          <button
            type="button"
            className="forget-key"
            onClick={() => {
              readKey.clear();
              page.reload();
            }}
          >
            Forget key
          </button>
        )}
      </header>
      {demo && <DemoBanner demo={demo} />}
      <main className="page">
        <Page route={route} />
      </main>
    </DataContext.Provider>
  );
}

function Page({ route }: { route: Route }) {
  switch (route.page) {
    case "runs":
      return <RunsPage />;
    case "run":
      return <RunPage key={route.runId} runId={route.runId} />;
    case "timeline":
      return <TimelinePage runId={route.runId} scenario={route.scenario} trial={route.trial} />;
    case "compare":
      return <ComparePage base={route.base} head={route.head} />;
    case "not_found":
      return (
        <p>
          No page at <span className="mono">{route.path}</span>. <a href={href.runs()}>Back to the runs</a>.
        </p>
      );
  }
}

// Only an https link is shown: the banner's link comes from the export's config.json.
function safeLink(link: string | null | undefined): string | null {
  return link && /^https:\/\//.test(link) ? link : null;
}

function DemoBanner({ demo }: { demo: DemoInfo }) {
  const link = safeLink(demo.link);
  return (
    <div className="demo-banner" role="note">
      <strong>Public demo.</strong> Read-only runs of AgentClearance's scripted demo agent, with synthetic data
      and mocked tools. Exported {formatTime(demo.generated_at)}
      {demo.built_from ? ` from ${demo.built_from}` : ""}. Try it yourself: <code>pip install agentclearance</code>
      {link && (
        <>
          {" "}
          · <a href={link}>Source on GitHub</a>
        </>
      )}
    </div>
  );
}

