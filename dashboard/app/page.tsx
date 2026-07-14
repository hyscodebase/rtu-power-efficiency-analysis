import dashboardData from "./data/dashboard-data.json";
import { Dashboard, type DashboardData } from "./Dashboard";

export default function Home() {
  return <Dashboard data={dashboardData as DashboardData} />;
}
