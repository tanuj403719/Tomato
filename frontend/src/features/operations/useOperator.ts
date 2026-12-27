import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ApiError } from "@/api/errors";
import {
  getSystemState,
  signInOperator,
  signOutOperator,
  type OperatorView,
} from "@/api/operations";

/**
 * Name of the operator's data in the store. It has nothing in common with the names of the demo
 * session, so no page of a visitor can read it by mistake.
 */
const OPERATOR_KEY = ["operator", "system"];

/** Pause between two questions, in milliseconds. The backend counts at most every five seconds. */
const POLL_MS = 10_000;

/**
 * Reads the queues of the whole system, if somebody is signed in as an operator.
 *
 * The backend decides about that with every request. This page never knows a secret: the proof is
 * in a cookie that no JavaScript can read.
 */
export function useSystemState() {
  return useQuery<OperatorView, ApiError>({
    queryKey: OPERATOR_KEY,
    queryFn: ({ signal }) => getSystemState(signal),
    // Somebody who is not signed in is not signed in five seconds later either.
    refetchInterval: ({ state }) =>
      state.data?.access === "signed-in" ? POLL_MS : false,
    retry: false,
    // The numbers are forgotten as soon as the page is left.
    gcTime: 0,
  });
}

/** Signs in with the operator code, and then reads the numbers. */
export function useOperatorSignIn() {
  const queryClient = useQueryClient();
  return useMutation<void, ApiError, string>({
    mutationFn: signInOperator,
    // Returned, so the button stays locked until the numbers are there.
    onSuccess: () => queryClient.invalidateQueries({ queryKey: OPERATOR_KEY }),
  });
}

/** Signs out, and removes the numbers from the page at once. */
export function useOperatorSignOut() {
  const queryClient = useQueryClient();
  return useMutation<void, ApiError>({
    mutationFn: signOutOperator,
    onSuccess: async () => {
      // An older question may still be on its way, and its answer would bring the numbers back.
      await queryClient.cancelQueries({ queryKey: OPERATOR_KEY });
      queryClient.setQueryData<OperatorView>(OPERATOR_KEY, { access: "signed-out" });
    },
  });
}
