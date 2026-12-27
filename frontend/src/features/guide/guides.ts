import { restaurantPortal, riderPortal } from "@/config/portals";
import { operationsPath } from "@/features/operations/sections";

/** What a visitor should do on a page, and what must happen then. */
export interface TestGuide {
  /** What the page demonstrates. */
  shows: string;
  /** What to do, one action after the other. */
  steps: string[];
  /** What the visitor sees if everything works. */
  result: string;
  /** Where to continue. Left out if the next page opens by itself. */
  next?: { name: string; to: string };
}

/**
 * The instructions of every page. All texts are in this one file, so it is easy to see whether they
 * still fit together. Words in quotation marks are the names of buttons and headings on the pages.
 */
export const testGuides = {
  customer: {
    shows: "A customer places an order. This is where every delivery begins.",
    steps: [
      "Choose one of the three customers, or keep the first one.",
      "Choose a restaurant and remember its name. All other fields are already filled in.",
      "Click “Place order”.",
    ],
    result:
      "The page of your new order opens, with the status “Payment pending”. Continue there with the payment.",
  },
  customerOrder: {
    shows: "Payment and live tracking of one order, as its customer sees them.",
    steps: [
      "Click “Pay”. The restaurant now has limited time to accept, shown as a countdown.",
      "Before it ends, open the Restaurant Portal, choose the same restaurant and accept the order.",
      "When a rider has the order, come back to this page and watch the map.",
    ],
    result:
      "The progress and the position of the rider change by themselves, without a reload. At the end you see “Delivery completed”.",
    next: { name: restaurantPortal.name, to: restaurantPortal.path },
  },
  restaurant: {
    shows:
      "A restaurant decides about paid orders and tells the riders when food is ready.",
    steps: [
      "Choose the restaurant where you have ordered. Its order must be paid.",
      "Click “Accept order” before the countdown ends.",
      "Click “Mark as ready”.",
      "Optional: reject another paid order with “Reject order”.",
    ],
    result:
      "The order moves to “Ready for pickup”, and the search for a rider begins. A rejected order is cancelled and refunded automatically.",
    next: { name: riderPortal.name, to: riderPortal.path },
  },
  rider: {
    shows: "Riders share their location, receive offers and deliver the orders.",
    steps: [
      "Choose a rider and click “Start sending locations”.",
      "Wait a few seconds for the offer of a ready order, and click “Accept” before its time is over.",
      "Click “Ride to the restaurant”, then “Mark as picked up”.",
      "Click “Ride to the customer”, then “Mark as delivered”.",
    ],
    result:
      "The rider moves on the map, also on the page of the customer’s order. After the delivery, the rider has a free place again.",
    next: { name: "Dispatch Control Center", to: operationsPath() },
  },
  overview: {
    shows: "All riders, orders and decisions of your demo at a glance.",
    steps: [
      "Play an order in the portals, or start “Complete Delivery Journey” under “Demo scenarios”.",
      "Come back and compare the numbers, the map and “Recent activity” with what you did.",
      "Click the name of a number, for example “Active orders”, to see the details.",
    ],
    result: "Within a few seconds, every action from the portals appears here by itself.",
    next: { name: "Fleet map", to: operationsPath("map") },
  },
  map: {
    shows: "Where the riders, restaurants and open deliveries are right now.",
    steps: [
      "In the Rider Portal, start sending locations for at least one rider, then come back.",
      "Choose a rider, a customer or a restaurant on the map to see its details.",
      "Tick “Show the search radius” to see where dispatch looks for riders.",
    ],
    result:
      "Online riders are on the map and move while they ride. A rider who stops sending becomes pale.",
    next: { name: "Orders", to: operationsPath("orders") },
  },
  orders: {
    shows:
      "Food, payment and the search for a rider are three separate states of an order.",
    steps: [
      "Place an order in the Customer Portal if the list is empty.",
      "Try the filters “Food status” and “Search for a rider”.",
      "Click the number of an order to see its whole history.",
    ],
    result: "The list shows only matching orders, and their states change by themselves.",
    next: { name: "Riders", to: operationsPath("riders") },
  },
  order: {
    shows: "The complete way of one order through the system.",
    steps: [
      "Look at “Food” to see when each step happened.",
      "Look at “Way to the dispatch worker” to follow the message that the food is ready.",
      "Look at “Offers” to see which riders were asked, and who accepted.",
    ],
    result:
      "Every step has its real time from the database, and at most one rider has accepted.",
    next: { name: "Riders", to: operationsPath("riders") },
  },
  riders: {
    shows: "Who is online, and how many orders each rider carries.",
    steps: [
      "In the Rider Portal, start sending locations for one or more riders.",
      "Accept an offer there, then come back to this page.",
      "Compare the taken places before and after a delivery.",
    ],
    result:
      "Riders who send a location are online. Each accepted order takes one place, and a delivery frees it again.",
    next: { name: "Dispatch activity", to: operationsPath("activity") },
  },
  activity: {
    shows: "What the backend has done and decided, step by step.",
    steps: [
      "Choose one of your orders in the list “Order”.",
      "Read the timeline from the bottom to the top. The newest entry is at the top.",
      "Choose “Offers and answers” in the list “Show” to see only the search for a rider.",
    ],
    result:
      "You find the payment, the events, the offers and the rider who was assigned, each with its time.",
    next: { name: "Performance", to: operationsPath("performance") },
  },
  performance: {
    shows: "How fast the system works, now in your demo and earlier in load tests.",
    steps: [
      "Deliver at least one order, or start “Complete Delivery Journey” under “Demo scenarios”.",
      "Look at “Speed of your orders”. These numbers come from your own demo.",
      "Compare them with “Earlier load tests”, which were measured with much more traffic.",
    ],
    result:
      "The steps of your own orders have measured times. “Whole system” is for operators only, and you do not need it.",
    next: { name: "Demo scenarios", to: operationsPath("scenarios") },
  },
  scenarios: {
    shows:
      "Twelve real situations at the push of a button, such as three riders who want the same order.",
    steps: [
      "Click “Start” at “Complete Delivery Journey”. It takes about 35 seconds.",
      "Keep this browser tab open and watch the steps and checks.",
      "Start any other scenario. Each card says what it shows and how long it takes.",
    ],
    result:
      "At the end you read “Passed”, and below it what you have just seen. Every check compares an answer of the backend.",
    next: { name: "Dispatch activity", to: operationsPath("activity") },
  },
} as const satisfies Record<string, TestGuide>;

/** Name of a page that has instructions. */
export type GuideName = keyof typeof testGuides;
