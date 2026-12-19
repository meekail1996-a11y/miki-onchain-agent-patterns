// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../contracts/Pattern2_TokenBucket.sol";
import "../contracts/DemoToken.sol";
import "@openzeppelin/contracts/utils/math/Math.sol";
import "@openzeppelin/contracts/token/ERC20/IERC20.sol";

contract BucketReceiver {
    uint256 public received;

    receive() external payable {
        received += msg.value;
    }
}

// Test doubles for strict ERC-20 return-data handling.
contract BucketFalseReturnToken {
    function transfer(address, uint256) external pure returns (bool) {
        return false;
    }
}

contract BucketVoidReturnToken {
    mapping(address => uint256) public balanceOf;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address to, uint256 amount) external {
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
    }
}

contract BucketNonBooleanReturnToken {
    function transfer(address, uint256) external pure returns (uint256) {
        return 2;
    }
}

contract BucketReentrantReceiver {
    Pattern2_TokenBucket public executor;
    Pattern1_PlannerExecutor.Intent private secondIntent;
    bytes private secondSignature;
    bool public attempted;
    bool public succeeded;

    constructor(address executor_) {
        executor = Pattern2_TokenBucket(payable(executor_));
    }

    function configure(
        Pattern1_PlannerExecutor.Intent calldata intent,
        bytes calldata signature
    ) external {
        secondIntent = intent;
        secondSignature = signature;
    }

    receive() external payable {
        if (attempted) return;
        attempted = true;
        try executor.execute(secondIntent, secondSignature) {
            succeeded = true;
        } catch {
            succeeded = false;
        }
    }
}

contract Pattern2TokenBucketTest is Test {
    Pattern2_TokenBucket internal executor;
    BucketReceiver internal receiver;
    DemoToken internal token;

    address internal signer;
    uint256 internal signerKey;

    uint256 internal constant CAPACITY = 25 ether;
    uint256 internal constant RATE_PER_DAY = 100 ether;
    uint256 internal constant PER_TX = 10 ether;

    function setUp() public {
        (signer, signerKey) = makeAddrAndKey("bucket-signer");
        executor = new Pattern2_TokenBucket(
            signer,
            CAPACITY,
            RATE_PER_DAY,
            PER_TX
        );
        receiver = new BucketReceiver();
        executor.addTarget(address(receiver));
        vm.deal(address(executor), 100 ether);

        token = new DemoToken(1_000_000_000);
        token.transfer(address(executor), 1_000_000_000);
        executor.addTarget(address(token));
        executor.addMeteredToken(
            address(token),
            25_000_000,
            100_000_000,
            10_000_000
        );
    }

    function _sign(
        Pattern1_PlannerExecutor.Intent memory intent
    ) internal view returns (bytes memory) {
        bytes32 typeHash = keccak256(
            "Intent(address target,uint256 value,bytes data,uint256 nonce,uint256 deadline)"
        );
        bytes32 structHash = keccak256(
            abi.encode(
                typeHash,
                intent.target,
                intent.value,
                keccak256(intent.data),
                intent.nonce,
                intent.deadline
            )
        );
        bytes32 domainSeparator = keccak256(
            abi.encode(
                keccak256(
                    "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
                ),
                keccak256(bytes("Pattern1_PlannerExecutor")),
                keccak256(bytes("1")),
                block.chainid,
                address(executor)
            )
        );
        bytes32 digest = keccak256(
            abi.encodePacked("\x19\x01", domainSeparator, structHash)
        );
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(signerKey, digest);
        return abi.encodePacked(r, s, v);
    }

    function _nativeIntent(
        address target,
        uint256 amount,
        uint256 intentNonce
    ) internal view returns (Pattern1_PlannerExecutor.Intent memory) {
        return Pattern1_PlannerExecutor.Intent({
            target: target,
            value: amount,
            data: "",
            nonce: intentNonce,
            deadline: block.timestamp + 1 days
        });
    }

    function _tokenIntent(
        uint256 amount,
        uint256 intentNonce
    ) internal view returns (Pattern1_PlannerExecutor.Intent memory) {
        return Pattern1_PlannerExecutor.Intent({
            target: address(token),
            value: 0,
            data: abi.encodeCall(IERC20.transfer, (address(receiver), amount)),
            nonce: intentNonce,
            deadline: block.timestamp + 1 days
        });
    }

    function test_NativeAmountExactlyAtPerTxCapSucceeds() public {
        Pattern1_PlannerExecutor.Intent memory intent =
            _nativeIntent(address(receiver), PER_TX, 0);
        executor.execute(intent, _sign(intent));

        assertEq(receiver.received(), PER_TX);
        assertEq(executor.remainingNative(), CAPACITY - PER_TX);
        assertEq(executor.nonce(), 1);
    }

    function test_NativeAmountOneUnitAbovePerTxCapReverts() public {
        Pattern1_PlannerExecutor.Intent memory intent =
            _nativeIntent(address(receiver), PER_TX + 1, 0);

        vm.expectRevert(Pattern2_TokenBucket.PerTxCapExceeded.selector);
        executor.execute(intent, _sign(intent));

        assertEq(executor.nonce(), 0);
        assertEq(executor.remainingNative(), CAPACITY);
    }

    function test_ThreeNativeExecutionsConsumeCapacityAndFourthReverts() public {
        uint256[3] memory amounts = [uint256(10 ether), uint256(10 ether), uint256(5 ether)];

        for (uint256 i; i < amounts.length; ++i) {
            Pattern1_PlannerExecutor.Intent memory intent =
                _nativeIntent(address(receiver), amounts[i], i);
            executor.execute(intent, _sign(intent));
        }

        assertEq(executor.remainingNative(), 0);

        Pattern1_PlannerExecutor.Intent memory fourth =
            _nativeIntent(address(receiver), 1, 3);
        vm.expectRevert(Pattern2_TokenBucket.RateLimitExceeded.selector);
        executor.execute(fourth, _sign(fourth));

        assertEq(executor.nonce(), 3);
        assertEq(receiver.received(), CAPACITY);
    }

    function test_LongIdleRestoresOnlyCapacityAndPerTxStillApplies() public {
        uint256[3] memory amounts = [uint256(10 ether), uint256(10 ether), uint256(5 ether)];
        for (uint256 i; i < amounts.length; ++i) {
            Pattern1_PlannerExecutor.Intent memory intent =
                _nativeIntent(address(receiver), amounts[i], i);
            executor.execute(intent, _sign(intent));
        }

        vm.warp(block.timestamp + 30 days);
        assertEq(executor.remainingNative(), CAPACITY);

        Pattern1_PlannerExecutor.Intent memory oversized =
            _nativeIntent(address(receiver), PER_TX + 1, 3);
        vm.expectRevert(Pattern2_TokenBucket.PerTxCapExceeded.selector);
        executor.execute(oversized, _sign(oversized));

        Pattern1_PlannerExecutor.Intent memory valid =
            _nativeIntent(address(receiver), PER_TX, 3);
        executor.execute(valid, _sign(valid));
        assertEq(executor.remainingNative(), CAPACITY - PER_TX);

        Pattern1_PlannerExecutor.Intent memory second =
            _nativeIntent(address(receiver), PER_TX, 4);
        executor.execute(second, _sign(second));

        Pattern1_PlannerExecutor.Intent memory third =
            _nativeIntent(address(receiver), 5 ether, 5);
        executor.execute(third, _sign(third));

        assertEq(executor.remainingNative(), 0);
        assertEq(receiver.received(), 2 * CAPACITY);
    }

    function test_TwoBackToBackNativeSpendsCannotExceedCapacity() public {
        Pattern2_TokenBucket largerPerTx = new Pattern2_TokenBucket(
            signer,
            CAPACITY,
            RATE_PER_DAY,
            CAPACITY
        );
        BucketReceiver target = new BucketReceiver();
        largerPerTx.addTarget(address(target));
        vm.deal(address(largerPerTx), 100 ether);

        Pattern1_PlannerExecutor.Intent memory first =
            Pattern1_PlannerExecutor.Intent({
                target: address(target),
                value: 20 ether,
                data: "",
                nonce: 0,
                deadline: block.timestamp + 1 days
            });
        largerPerTx.execute(first, _signFor(address(largerPerTx), first));

        Pattern1_PlannerExecutor.Intent memory second =
            Pattern1_PlannerExecutor.Intent({
                target: address(target),
                value: 6 ether,
                data: "",
                nonce: 1,
                deadline: block.timestamp + 1 days
            });
        vm.expectRevert(Pattern2_TokenBucket.RateLimitExceeded.selector);
        largerPerTx.execute(second, _signFor(address(largerPerTx), second));
    }

    function _signFor(
        address verifyingContract,
        Pattern1_PlannerExecutor.Intent memory intent
    ) internal view returns (bytes memory) {
        bytes32 typeHash = keccak256(
            "Intent(address target,uint256 value,bytes data,uint256 nonce,uint256 deadline)"
        );
        bytes32 structHash = keccak256(
            abi.encode(
                typeHash,
                intent.target,
                intent.value,
                keccak256(intent.data),
                intent.nonce,
                intent.deadline
            )
        );
        bytes32 domainSeparator = keccak256(
            abi.encode(
                keccak256(
                    "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
                ),
                keccak256(bytes("Pattern1_PlannerExecutor")),
                keccak256(bytes("1")),
                block.chainid,
                verifyingContract
            )
        );
        bytes32 digest = keccak256(
            abi.encodePacked("\x19\x01", domainSeparator, structHash)
        );
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(signerKey, digest);
        return abi.encodePacked(r, s, v);
    }

    function test_InvalidZeroAndOversizedLimitConfigurationsRevert() public {
        vm.expectRevert(Pattern2_TokenBucket.InvalidBucketConfig.selector);
        executor.setNativeLimits(0, RATE_PER_DAY, 1);

        vm.expectRevert(Pattern2_TokenBucket.InvalidBucketConfig.selector);
        executor.setNativeLimits(CAPACITY, RATE_PER_DAY, 0);

        vm.expectRevert(Pattern2_TokenBucket.InvalidBucketConfig.selector);
        executor.setNativeLimits(CAPACITY, RATE_PER_DAY, CAPACITY + 1);

        vm.expectRevert(Pattern2_TokenBucket.InvalidBucketConfig.selector);
        executor.setNativeLimits(CAPACITY, CAPACITY - 1, 1);
    }

    function test_TokenTransferAtExactPerTxCapSucceeds() public {
        Pattern1_PlannerExecutor.Intent memory intent = _tokenIntent(10_000_000, 0);
        executor.execute(intent, _sign(intent));

        assertEq(token.balanceOf(address(receiver)), 10_000_000);
        assertEq(executor.remainingToken(address(token)), 15_000_000);
    }

    function test_TokenTransferOneUnitAbovePerTxCapReverts() public {
        Pattern1_PlannerExecutor.Intent memory intent = _tokenIntent(10_000_001, 0);
        vm.expectRevert(Pattern2_TokenBucket.PerTxCapExceeded.selector);
        executor.execute(intent, _sign(intent));
        assertEq(token.balanceOf(address(receiver)), 0);
        assertEq(executor.nonce(), 0);
    }

    function test_ZeroTokenAmountReverts() public {
        Pattern1_PlannerExecutor.Intent memory intent = _tokenIntent(0, 0);
        vm.expectRevert(Pattern2_TokenBucket.ZeroAmount.selector);
        executor.execute(intent, _sign(intent));
    }

    function test_UnregisteredTokenCannotExposeRemainingOrExecuteTransfer() public {
        DemoToken unregistered = new DemoToken(1_000_000);
        executor.addTarget(address(unregistered));

        vm.expectRevert(Pattern2_TokenBucket.TokenNotRegistered.selector);
        executor.remainingToken(address(unregistered));

        Pattern1_PlannerExecutor.Intent memory intent =
            Pattern1_PlannerExecutor.Intent({
                target: address(unregistered),
                value: 0,
                data: abi.encodeCall(IERC20.transfer, (address(receiver), 1)),
                nonce: 0,
                deadline: block.timestamp + 1 days
            });
        vm.expectRevert(Pattern2_TokenBucket.TokenNotRegistered.selector);
        executor.execute(intent, _sign(intent));
    }

    function test_PreExistingAllowanceCanBePulledOutsideExecutorAccounting() public {
        address spender = makeAddr("pre-existing-spender");
        vm.prank(address(executor));
        token.approve(spender, 1_000_000);

        uint256 beforeRemaining = executor.remainingToken(address(token));
        vm.prank(spender);
        token.transferFrom(address(executor), spender, 1_000_000);

        assertEq(token.balanceOf(spender), 1_000_000);
        assertEq(executor.nonce(), 0);
        assertEq(executor.remainingToken(address(token)), beforeRemaining);
    }

    function test_NativeAndTokenBucketsAreIndependent() public {
        Pattern1_PlannerExecutor.Intent memory nativeIntent =
            _nativeIntent(address(receiver), PER_TX, 0);
        executor.execute(nativeIntent, _sign(nativeIntent));

        Pattern1_PlannerExecutor.Intent memory tokenIntent = _tokenIntent(10_000_000, 1);
        executor.execute(tokenIntent, _sign(tokenIntent));

        assertEq(executor.remainingNative(), CAPACITY - PER_TX);
        assertEq(executor.remainingToken(address(token)), 15_000_000);
    }

    function test_RefillAcrossMidnightIsContinuousNotCalendarReset() public {
        vm.warp(86_399);

        Pattern1_PlannerExecutor.Intent memory spend =
            _nativeIntent(address(receiver), CAPACITY, 0);
        // Use a fresh executor whose per-transaction limit equals its capacity.
        Pattern2_TokenBucket fullBurst = new Pattern2_TokenBucket(
            signer,
            CAPACITY,
            RATE_PER_DAY,
            CAPACITY
        );
        BucketReceiver target = new BucketReceiver();
        fullBurst.addTarget(address(target));
        vm.deal(address(fullBurst), 100 ether);

        spend.target = address(target);
        fullBurst.execute(spend, _signFor(address(fullBurst), spend));
        assertEq(fullBurst.remainingNative(), 0);

        vm.warp(86_401);
        uint256 expected = Math.mulDiv(2, RATE_PER_DAY, 1 days);
        assertEq(fullBurst.remainingNative(), expected);
    }

    function test_ReentrancyCannotSpendNativeBucketTwice() public {
        BucketReentrantReceiver reentrant =
            new BucketReentrantReceiver(address(executor));
        executor.addTarget(address(reentrant));

        Pattern1_PlannerExecutor.Intent memory second =
            _nativeIntent(address(reentrant), 10 ether, 1);
        reentrant.configure(second, _sign(second));

        Pattern1_PlannerExecutor.Intent memory first =
            _nativeIntent(address(reentrant), 10 ether, 0);
        executor.execute(first, _sign(first));

        assertTrue(reentrant.attempted());
        assertFalse(reentrant.succeeded());
        assertEq(executor.nonce(), 1);
        assertEq(executor.remainingNative(), 15 ether);
    }

    function test_ReducingCapacityClampsAvailableNativeAndTokenCredit() public {
        Pattern1_PlannerExecutor.Intent memory nativeIntent =
            _nativeIntent(address(receiver), PER_TX, 0);
        executor.execute(nativeIntent, _sign(nativeIntent));

        Pattern1_PlannerExecutor.Intent memory tokenIntent = _tokenIntent(10_000_000, 1);
        executor.execute(tokenIntent, _sign(tokenIntent));

        executor.setNativeLimits(5 ether, RATE_PER_DAY, 5 ether);
        executor.setTokenLimits(address(token), 5_000_000, 100_000_000, 5_000_000);

        assertEq(executor.remainingNative(), 5 ether);
        assertEq(executor.remainingToken(address(token)), 5_000_000);
    }

    function test_TokenBucketRefillsAfterIdlePeriodButNeverAboveCapacity() public {
        Pattern1_PlannerExecutor.Intent memory intent = _tokenIntent(10_000_000, 0);
        executor.execute(intent, _sign(intent));
        assertEq(executor.remainingToken(address(token)), 15_000_000);

        vm.warp(block.timestamp + 30 days);
        assertEq(executor.remainingToken(address(token)), 25_000_000);
    }

    function test_FalseReturnTokenRevertsAndRollsBackAccounting() public {
        BucketFalseReturnToken badToken = new BucketFalseReturnToken();
        executor.addTarget(address(badToken));
        executor.addMeteredToken(address(badToken), 25, 100, 10);

        Pattern1_PlannerExecutor.Intent memory intent = _intentForBadToken(
            address(badToken),
            5,
            0
        );

        vm.expectRevert(Pattern2_TokenBucket.TokenTransferFailed.selector);
        executor.execute(intent, _sign(intent));

        assertEq(executor.nonce(), 0);
        assertEq(executor.remainingToken(address(badToken)), 25);
    }

    function test_EmptyReturnTokenRevertsAndRollsBackAccounting() public {
        BucketVoidReturnToken badToken = new BucketVoidReturnToken();
        badToken.mint(address(executor), 100);
        executor.addTarget(address(badToken));
        executor.addMeteredToken(address(badToken), 25, 100, 10);

        Pattern1_PlannerExecutor.Intent memory intent = _intentForBadToken(
            address(badToken),
            5,
            0
        );

        vm.expectRevert(Pattern2_TokenBucket.TokenTransferFailed.selector);
        executor.execute(intent, _sign(intent));

        assertEq(executor.nonce(), 0);
        assertEq(executor.remainingToken(address(badToken)), 25);
        assertEq(badToken.balanceOf(address(executor)), 100);
    }

    function test_NonBooleanReturnTokenRevertsAndRollsBackAccounting() public {
        BucketNonBooleanReturnToken badToken = new BucketNonBooleanReturnToken();
        executor.addTarget(address(badToken));
        executor.addMeteredToken(address(badToken), 25, 100, 10);

        Pattern1_PlannerExecutor.Intent memory intent = _intentForBadToken(
            address(badToken),
            5,
            0
        );

        vm.expectRevert(Pattern2_TokenBucket.TokenTransferFailed.selector);
        executor.execute(intent, _sign(intent));

        assertEq(executor.nonce(), 0);
        assertEq(executor.remainingToken(address(badToken)), 25);
    }


    function testFuzz_NativeRefillNeverExceedsCapacity(uint256 elapsed) public {
        elapsed = bound(elapsed, 0, 365 days);
        Pattern1_PlannerExecutor.Intent memory intent =
            _nativeIntent(address(receiver), PER_TX, 0);
        executor.execute(intent, _sign(intent));

        vm.warp(block.timestamp + elapsed);
        uint256 expectedAdded = Math.mulDiv(elapsed, RATE_PER_DAY, 1 days);
        uint256 expected = CAPACITY - PER_TX + expectedAdded;
        if (expected > CAPACITY) expected = CAPACITY;
        assertEq(executor.remainingNative(), expected);
        assertLe(executor.remainingNative(), CAPACITY);
    }

    function testFuzz_ConfigChangeNeverCreatesCreditAboveNewCapacity(
        uint256 elapsed,
        uint256 newCapacity
    ) public {
        elapsed = bound(elapsed, 0, 30 days);
        newCapacity = bound(newCapacity, 1 ether, RATE_PER_DAY);
        Pattern1_PlannerExecutor.Intent memory intent =
            _nativeIntent(address(receiver), PER_TX, 0);
        executor.execute(intent, _sign(intent));

        vm.warp(block.timestamp + elapsed);
        uint256 before = executor.remainingNative();
        executor.setNativeLimits(newCapacity, RATE_PER_DAY, newCapacity);
        uint256 afterChange = executor.remainingNative();
        assertLe(afterChange, newCapacity);
        assertLe(afterChange, before);
    }

    function testFuzz_TokenRefillIsMonotonicAndCapped(uint256 firstElapsed, uint256 secondElapsed) public {
        firstElapsed = bound(firstElapsed, 0, 30 days);
        secondElapsed = bound(secondElapsed, 0, 30 days);
        Pattern1_PlannerExecutor.Intent memory intent = _tokenIntent(10_000_000, 0);
        executor.execute(intent, _sign(intent));

        vm.warp(block.timestamp + firstElapsed);
        uint256 firstRemaining = executor.remainingToken(address(token));
        vm.warp(block.timestamp + secondElapsed);
        uint256 secondRemaining = executor.remainingToken(address(token));
        assertGe(secondRemaining, firstRemaining);
        assertLe(secondRemaining, 25_000_000);
    }

    function _intentForBadToken(
        address badToken,
        uint256 amount,
        uint256 intentNonce
    ) internal view returns (Pattern1_PlannerExecutor.Intent memory) {
        return Pattern1_PlannerExecutor.Intent({
            target: badToken,
            value: 0,
            data: abi.encodeWithSelector(bytes4(0xa9059cbb), address(receiver), amount),
            nonce: intentNonce,
            deadline: block.timestamp + 1 days
        });
    }

}
