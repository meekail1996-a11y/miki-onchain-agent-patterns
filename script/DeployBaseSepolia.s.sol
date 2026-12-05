// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import {Script} from "forge-std/Script.sol";
import {console2} from "forge-std/console2.sol";
import {DemoToken} from "../contracts/DemoToken.sol";
import {Pattern2_BoundedAutonomy} from "../contracts/Pattern2_BoundedAutonomy.sol";

contract DeployBaseSepolia is Script {
    uint256 private constant INITIAL_SUPPLY = 1_000_000_000_000;
    uint256 private constant EXECUTOR_ALLOCATION = 100_000_000;
    uint256 private constant TOKEN_DAILY_CAP = 10_000_000;

    address private constant DEPLOYER =
        0x307D0379045B055e0b1Fe58AFebeE6070559fa0F;

    address private constant AGENT_SIGNER =
        0xB8A38aa0f8446bA6FF392a9d295a8ec62b65821d;

    function run() external {
        require(block.chainid == 84532, "Wrong network");

        vm.startBroadcast();

        DemoToken token = new DemoToken(INITIAL_SUPPLY);

        Pattern2_BoundedAutonomy executor =
            new Pattern2_BoundedAutonomy(AGENT_SIGNER, 0);

        executor.addTarget(address(token));
        executor.addMeteredToken(address(token), TOKEN_DAILY_CAP);

        require(
            token.transfer(address(executor), EXECUTOR_ALLOCATION),
            "Executor funding failed"
        );

        vm.stopBroadcast();

        require(executor.admin() == DEPLOYER, "Wrong admin");
        require(executor.agentSigner() == AGENT_SIGNER, "Wrong signer");
        require(executor.allowedTargets(address(token)), "Target not allowed");
        require(executor.meteredTokenKnown(address(token)), "Token not metered");
        require(
            executor.tokenCapPerDay(address(token)) == TOKEN_DAILY_CAP,
            "Wrong token cap"
        );
        require(
            token.balanceOf(address(executor)) == EXECUTOR_ALLOCATION,
            "Wrong executor balance"
        );
        require(token.totalSupply() == INITIAL_SUPPLY, "Wrong total supply");

        console2.log("DemoToken:", address(token));
        console2.log("Pattern2 Executor:", address(executor));
        console2.log("Admin:", executor.admin());
        console2.log("Agent Signer:", executor.agentSigner());
        console2.log("Executor Token Balance:", token.balanceOf(address(executor)));
        console2.log("Token Daily Cap:", executor.tokenCapPerDay(address(token)));
    }
}