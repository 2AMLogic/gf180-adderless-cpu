// The documented limit: with the difference bits optimised away, a
// subtractor's borrow IS the comparator a < b.  The mapped check passes it.
module borrow_only_pruned (input wire [7:0] a, input wire [7:0] b,
                           output wire borrow);
    wire [8:0] w;
    assign w[0] = 1'b0;
    genvar i;
    generate for (i = 0; i < 8; i = i + 1) begin : bits
        assign w[i+1] = (~a[i] & b[i]) | (~(a[i] ^ b[i]) & w[i]);
    end endgenerate
    assign borrow = w[8];
endmodule
