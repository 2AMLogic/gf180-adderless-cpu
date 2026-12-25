// Unary-prefix decrementer: must pass.
module decrementer (input wire [7:0] a, output wire [7:0] y, output wire borrow);
    wire [7:0] toggle = {~|a[6:0], ~|a[5:0], ~|a[4:0], ~|a[3:0],
                         ~|a[2:0], ~|a[1:0], ~a[0], 1'b1};
    assign y = a ^ toggle;
    assign borrow = ~|a;
endmodule
