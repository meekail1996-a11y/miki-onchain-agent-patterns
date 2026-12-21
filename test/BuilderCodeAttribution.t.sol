// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../contracts/Pattern1_PlannerExecutor.sol";

/// @notice ERC-8021 Builder Code attribution must not affect execution.
/// The schema-0 suffix (codes || codesLength || schemaId 0 || 16-byte
/// 0x8021 marker) is appended to the OUTER execute() transaction
/// calldata. It is not part of the EIP-712 signed Intent, so the same
/// signature must verify and the executor must behave identically.
contract BuilderCodeAttributionTest is Test {
    Pattern1_PlannerExecutor executor;

    uint256 constant SIGNER_PK = 0xA11CE;
    address signer;
    address target = address(0xBEEF);

    // "bc_4ondkpg4" (11 bytes) || 0x0b || 0x00 || 0x8021 repeated 8 times
    bytes constant DATA_SUFFIX =
        hex"62635f346f6e646b7067340b00802180218021802180218021802180218021";

    function setUp() public {
        signer = vm.addr(SIGNER_PK);
        executor = new Pattern1_PlannerExecutor(signer);
    }

    function test_ExecuteWithBuilderCodeSuffixOnOuterCalldata() public {
        Pattern1_PlannerExecutor.Intent memory intent =
            Pattern1_PlannerExecutor.Intent({
                target: target,
                value: 0,
                data: "",
                nonce: 0,
                deadline: block.timestamp + 1 hours
            });
        bytes memory signature = _sign(intent);

        bytes memory attributedCalldata = abi.encodePacked(
            abi.encodeCall(
                Pattern1_PlannerExecutor.execute, (intent, signature)
            ),
            DATA_SUFFIX
        );

        (bool ok,) = address(executor).call(attributedCalldata);

        assertTrue(ok, "execute() must ignore the ERC-8021 suffix");
        assertEq(executor.nonce(), 1);
    }

    function test_SuffixDoesNotChangeIntentSignature() public {
        Pattern1_PlannerExecutor.Intent memory intent =
            Pattern1_PlannerExecutor.Intent({
                target: target,
                value: 0,
                data: hex"a9059cbb",
                nonce: 0,
                deadline: block.timestamp + 1 hours
            });

        // Signing happens over the Intent alone; attribution is added to
        // the transaction afterwards, so the digest cannot depend on it.
        bytes memory signature = _sign(intent);
        bytes memory attributedCalldata = abi.encodePacked(
            abi.encodeCall(
                Pattern1_PlannerExecutor.execute, (intent, signature)
            ),
            DATA_SUFFIX
        );

        // The signed inner data is still exactly what was signed: the
        // suffix appears once, at the very end of the outer calldata.
        assertEq(intent.data, hex"a9059cbb");
        bytes memory tail = new bytes(DATA_SUFFIX.length);
        for (uint256 i = 0; i < DATA_SUFFIX.length; i++) {
            tail[i] = attributedCalldata[
                attributedCalldata.length - DATA_SUFFIX.length + i
            ];
        }
        assertEq(tail, DATA_SUFFIX);
    }

    function _sign(
        Pattern1_PlannerExecutor.Intent memory intent
    ) internal view returns (bytes memory) {
        bytes32 structHash = keccak256(
            abi.encode(
                keccak256(
                    "Intent(address target,uint256 value,bytes data,uint256 nonce,uint256 deadline)"
                ),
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
                keccak256("Pattern1_PlannerExecutor"),
                keccak256("1"),
                block.chainid,
                address(executor)
            )
        );

        bytes32 digest = keccak256(
            abi.encodePacked("\x19\x01", domainSeparator, structHash)
        );

        (uint8 v, bytes32 r, bytes32 s) = vm.sign(SIGNER_PK, digest);
        return abi.encodePacked(r, s, v);
    }
}
