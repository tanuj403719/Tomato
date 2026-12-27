import type { RouteObject } from "react-router";
import {
  customerPortal,
  operationsPortal,
  restaurantPortal,
  riderPortal,
} from "@/config/portals";
import { CustomerPage } from "@/features/customer/CustomerPage";
import { OrderPage } from "@/features/customer/OrderPage";
import { ActivityPage } from "@/features/operations/ActivityPage";
import { FleetMapPage } from "@/features/operations/FleetMapPage";
import { OperationsOrderPage } from "@/features/operations/OperationsOrderPage";
import { OperationsOrdersPage } from "@/features/operations/OperationsOrdersPage";
import { OperationsOverviewPage } from "@/features/operations/OperationsOverviewPage";
import { OperationsRidersPage } from "@/features/operations/OperationsRidersPage";
import { PerformancePage } from "@/features/operations/PerformancePage";
import { operationsSections } from "@/features/operations/sections";
import { RestaurantPage } from "@/features/restaurant/RestaurantPage";
import { RiderPage } from "@/features/rider/RiderPage";
import { ScenariosPage } from "@/features/scenarios/ScenariosPage";
import { OperationsLayout } from "@/layouts/OperationsLayout";
import { RootLayout } from "@/layouts/RootLayout";
import { SiteLayout } from "@/layouts/SiteLayout";
import { NotFoundPage } from "@/pages/NotFoundPage";
import { RouteErrorPage } from "@/pages/RouteErrorPage";
import { LandingPage } from "@/pages/landing/LandingPage";

/**
 * Which address shows which page, and inside which layout.
 *
 * It is a plain list, so the browser and the tests can use the same one.
 *
 * Hiding a page here is never a protection. Everybody can read and change the code in their own
 * browser, so only the backend can decide who may see or change data.
 */
export const routes: RouteObject[] = [
  {
    element: <RootLayout />,
    errorElement: <RouteErrorPage />,
    children: [
      {
        element: <SiteLayout />,
        children: [
          { path: "/", element: <LandingPage /> },
          { path: customerPortal.path, element: <CustomerPage /> },
          { path: `${customerPortal.path}/orders/:orderId`, element: <OrderPage /> },
          { path: restaurantPortal.path, element: <RestaurantPage /> },
          { path: riderPortal.path, element: <RiderPage /> },
          // Every address without a page of its own, also unknown pages below /operations.
          { path: "*", element: <NotFoundPage /> },
        ],
      },
      {
        path: operationsPortal.path,
        element: <OperationsLayout />,
        children: [
          { index: true, element: <OperationsOverviewPage /> },
          { path: operationsSections.map.slug, element: <FleetMapPage /> },
          { path: operationsSections.orders.slug, element: <OperationsOrdersPage /> },
          {
            path: `${operationsSections.orders.slug}/:orderId`,
            element: <OperationsOrderPage />,
          },
          { path: operationsSections.riders.slug, element: <OperationsRidersPage /> },
          { path: operationsSections.activity.slug, element: <ActivityPage /> },
          { path: operationsSections.performance.slug, element: <PerformancePage /> },
          { path: operationsSections.scenarios.slug, element: <ScenariosPage /> },
        ],
      },
    ],
  },
];
