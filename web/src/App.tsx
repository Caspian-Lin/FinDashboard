import * as React from "react";
import { Routes, Route } from "react-router-dom";
import { AppShell } from "@/components/layout/AppShell";
import { EditionUnavailable } from "@/pages/EditionUnavailable";
import { ErrorBoundary } from "@/components/layout/ErrorBoundary";
import { Skeleton } from "@/components/ui/skeleton";
import { RESEARCH_EDITION } from "@/lib/edition";

const ResearchTopics = React.lazy(() => import("@/pages/research/ResearchTopics"));
const StrategyExplanationPage = React.lazy(() => import("@/pages/research/StrategyExplanationPage"));

/* Shared data domain (lazy) */
const DataBase = React.lazy(() => import("@/pages/data/DataBase"));

/* Research domain (lazy) */
const ResearchTools = React.lazy(() => import("@/pages/research/ResearchTools"));
const Opportunities = React.lazy(() => import("@/pages/research/Opportunities"));
const Starter = React.lazy(() => import("@/pages/research/Starter"));
const ResearchHome = React.lazy(() => import("@/pages/research/ResearchHome"));
const SymbolReview = React.lazy(() => import("@/pages/research/SymbolReview"));
const FactorLab = React.lazy(() => import("@/pages/research/FactorLab"));
const StrategyStudio = React.lazy(() => import("@/pages/research/StrategyStudio"));
const Experiments = React.lazy(() => import("@/pages/research/Experiments"));
const ResearchRuns = React.lazy(() => import("@/pages/research/ResearchRuns"));
const ResearchAudit = React.lazy(() => import("@/pages/research/ResearchAudit"));
const PortfolioRisk = React.lazy(() => import("@/pages/research/PortfolioRisk"));
const Simulation = React.lazy(() => import("@/pages/research/Simulation"));
const ResearchDocs = React.lazy(() => import("@/pages/research/ResearchDocs"));
const Reports = React.lazy(() => import("@/pages/research/Reports"));

/* Live trading domain (lazy) */
const Dashboard = React.lazy(() => import("@/pages/Dashboard"));
const Positions = React.lazy(() => import("@/pages/Positions"));
const Orders = React.lazy(() => import("@/pages/Orders"));
const Fills = React.lazy(() => import("@/pages/Fills"));
const Control = React.lazy(() => import("@/pages/Control"));

/* Tools (lazy) */
const Backtest = React.lazy(() => import("@/pages/Backtest"));
const Settings = React.lazy(() => import("@/pages/Settings"));
const Jobs = React.lazy(() => import("@/pages/Jobs"));
const NotFound = React.lazy(() => import("@/pages/NotFound"));

function PageLoader() {
  return (
    <div className="space-y-4 p-1">
      <Skeleton className="h-8 w-64" />
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <Skeleton key={i} className="h-24 w-full" />
        ))}
      </div>
      <Skeleton className="h-64 w-full" />
    </div>
  );
}

export default function App() {
  return (
    <AppShell>
      <ErrorBoundary>
        <React.Suspense fallback={<PageLoader />}>
          <Routes>
            {/* Shared data base(issue #512;一级入口,导航在「研究」组首位) */}
            <Route path="/data" element={<DataBase />} />

            {/* Research */}
            <Route path="/research" element={<ResearchHome />} />
            <Route path="/research/starter" element={<Starter />} />
            <Route path="/research/topics" element={<ResearchTopics />} />
            <Route path="/research/symbol" element={<SymbolReview />} />
            <Route path="/research/strategy-explanation" element={<StrategyExplanationPage />} />
            <Route path="/research/tools" element={<ResearchTools />} />
            <Route path="/research/opportunities" element={<Opportunities />} />
            <Route path="/research/factors" element={<FactorLab />} />
            <Route path="/research/strategy" element={<StrategyStudio />} />
            <Route path="/research/experiments" element={<Experiments />} />
            <Route path="/research/runs" element={<ResearchRuns />} />
            <Route path="/research/portfolio" element={<PortfolioRisk />} />
            <Route
              path="/research/simulation"
              element={RESEARCH_EDITION ? <EditionUnavailable capability="simulation" /> : <Simulation />}
            />
            <Route path="/research/docs" element={<ResearchDocs />} />
            <Route path="/research/reports" element={<Reports />} />

            {/* Deployment-specific entries. Research fallbacks never mount live components. */}
            <Route path="/" element={<ResearchHome workspace={!RESEARCH_EDITION} />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="/live" element={RESEARCH_EDITION ? <EditionUnavailable capability="live" /> : <Dashboard />} />
            <Route path="/positions" element={RESEARCH_EDITION ? <EditionUnavailable capability="live" /> : <Positions />} />
            <Route path="/orders" element={RESEARCH_EDITION ? <EditionUnavailable capability="live" /> : <Orders />} />
            <Route path="/fills" element={RESEARCH_EDITION ? <EditionUnavailable capability="live" /> : <Fills />} />
            <Route path="/control" element={RESEARCH_EDITION ? <EditionUnavailable capability="live" /> : <Control />} />

            {/* Tools */}
            <Route path="/backtest" element={<Backtest />} />
            <Route path="/jobs" element={<Jobs />} />
            <Route path="/research/audit" element={<ResearchAudit />} />

            {/* 404 */}
            <Route path="*" element={<NotFound />} />
          </Routes>
        </React.Suspense>
      </ErrorBoundary>
    </AppShell>
  );
}
